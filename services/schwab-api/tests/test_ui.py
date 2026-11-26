"""Authorization UI page rendering and its integration with the auth endpoints."""

from __future__ import annotations

import datetime
import re

from fastapi.testclient import TestClient
from schwab_api.main import create_app
from schwab_fakes import make_config, make_row


def test_index_renders_single_page(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    html = response.text
    # All functional pieces of the zero-build page are present.
    assert "Schwab API 授权管理" in html
    assert 'fetch("/api/v1/status")' in html
    assert 'fetch("/api/v1/auth/start"' in html
    assert 'fetch("/api/v1/auth/callback"' in html
    assert "Ready For Use" in html  # schwabdev-style troubleshooting hints
    assert "30 秒内有效" in html


def test_index_excluded_from_api_key_gate(tmp_path):
    from schwab_api.store import TokenStore

    config = make_config(api_key="sekrit")
    store = TokenStore(str(tmp_path / "tokens.db"))
    with TestClient(create_app(config=config, store=store)) as c:
        assert c.get("/").status_code == 200  # UI must load without a key


def test_ui_flow_status_then_auth_endpoints(client, store):
    """The exact sequence the page's JS performs works against the real routers."""
    # 1. initial status: unauthenticated
    status = client.get("/api/v1/status").json()
    assert status["authenticated"] is False

    # 2. start -> authorize URL (the page would open it in a new tab)
    start = client.post("/api/v1/auth/start").json()
    assert start["authorize_url"].startswith("https://api.schwabapi.com/v1/oauth/authorize")

    # 3. after pasting the callback URL, the page re-fetches status
    store.write(make_row(issued=datetime.datetime.now(datetime.timezone.utc)))
    status = client.get("/api/v1/status").json()
    assert status["authenticated"] is True
    assert status["access_token_ttl_seconds"] > 0


def test_index_renders_chain_countdown_markup(client):
    """页面内联 JS 必须消费 status 的链倒计时字段（浏览器端渲染，TestClient
    只能验证渲染代码与字段引用存在）。无元数据时不渲染链到期行，无专门提示。"""
    html = client.get("/").text
    assert "授权链到期（需重授权）" in html  # 正常态行
    assert "本次授权（链起点）" in html  # 授权链起点也必须展示
    assert "即将需要重新授权" in html  # chain_expiring_soon 黄色预警
    assert "授权链已过预计到期时间" in html  # chain_expired 红色
    assert "缺少链起点记录" not in html  # 旧库无专门分支
    assert "Access token 剩余" not in html  # 本地记账值不再展示
    assert "Refresh token 剩余" not in html
    for field in (
        "chain_started_at",
        "chain_expires_at",
        "chain_remaining_seconds",
        "chain_expiring_soon",
        "chain_expired",
        "chain_meta_missing",
    ):
        assert f"status.{field}" in html


def test_index_countdown_text_rules(client):
    """倒计时文案规则（页面 JS 无法在 pytest 内执行，哨兵校验源码规则本身）。

    - 过期文案只由 chain_expired 决定：fmtDuration 不得把 0 秒判为“已过期”
      （chain_remaining_seconds 是整秒截断值，死线前最后不足 1 秒会截成 0）。
    - 不足 1 分钟有专门文案。
    - 需要重授权的提示必须说明要勾选“强制重新授权”：默认入口在链临近/已过
      死线时会被 409 拦下，不说明则用户照做后得到“无需重新授权”的矛盾反馈。
    - 链时间渲染独立于状态分支（故障态也要显示起点与到期时间）。
    """
    html = client.get("/").text
    fmt = re.search(r"function fmtDuration\(sec\) \{(.*?)\n\}", html, re.S).group(1)
    # 0 秒不得判过期：chain_remaining_seconds 是整秒截断值（非负），死线前最后
    # 不足 1 秒会截成 0；过期与否统一由 chain_expired 决定（见 fmtRemaining）。
    fmt_returns = re.findall(r'return "([^"]*)";', fmt)  # 只看代码，不含注释
    assert fmt_returns and "已过期" not in fmt_returns
    assert "不足 1 分钟" in fmt_returns

    tips = ("即将需要重新授权", "授权链已过预计到期时间", "Refresh token 链已被 Schwab 拒绝", "Refresh token 已过期")
    for tip in tips:
        assert tip in html
    # render() 的链分支提示均带强制重授权说明：按语句匹配（文案是多个字符串拼接，跨引号）
    render = html[html.index("function render(status)") : html.index("async function refresh")]
    reauth_stmts = [s for s in re.findall(r"detail\.textContent = (.*?);", render, re.S) if "重新走一遍授权流程" in s]
    assert len(reauth_stmts) >= 4  # 链已死 / 本地过期 / 已过死线 / 临近死线
    for stmt in reauth_stmts:
        assert "勾选强制重新授权" in stmt, stmt
    # 链时间渲染在状态分支之后统一执行，只以 chain_meta_missing === false 为条件：
    # 凭据缺失等分支不得 return 跳过它（接口有数据就该显示）；必须严格等号，
    # 非 status 载荷（代理错误 JSON）没有该字段，`!undefined` 会误触发渲染。
    assert "if (status.chain_meta_missing === false) appendChainRows(detail, status);" in render
    creds_branch = render[render.index("!status.credentials_configured") : render.index("!status.authenticated")]
    assert "return;" not in creds_branch
    # 409 文案在链临近/已过死线时必须改口
    assert "chain_expiring_soon" in html[html.index("response.status === 409") :][:600]


def test_status_poll_rejects_non_2xx_payloads(client):
    """评审回归 F8：状态轮询不得把非 2xx 的 JSON 错误体当 status 渲染。

    代理返回 503 {"detail":...} 时，旧实现直接 render：credentials_configured /
    chain_meta_missing 均为 undefined，页面误报“未配置凭据”并渲染两行空链时间。
    """
    html = client.get("/").text
    refresh = html[html.index("async function refresh()") : html.index("refresh();\nsetInterval")]
    # 渲染前必须有 response.ok 门控，且非 2xx 分支不得调用 render
    assert "if (!response.ok)" in refresh
    gate = refresh.index("if (!response.ok)")
    # 结构性验证（不靠字符串“没出现”）：门控分支体内先 return，且体内不含 render 调用；
    # 正常渲染的 render( 位于门控分支之后。
    gate_body = refresh[gate : refresh.index("return;", gate)]
    assert "render(" not in gate_body
    assert gate < refresh.rindex("render(")
    # 错误态必须清空详情与保活区，避免上一次成功渲染的内容残留在错误徽标下
    show = html[html.index("function showUnreachable(reason)") : html.index("async function refresh()")]
    assert '$("detail").textContent = reason;' in show
    assert '$("keepalive").textContent = "";' in show
    assert "状态接口不可用" in html


def test_chain_meta_missing_is_always_present(tmp_path):
    """chain_meta_missing 在每个 status 响应里都必须存在（接口契约）。

    页面以 `!status.chain_meta_missing` 决定是否渲染链时间。早退路径（未认证、
    store 读取失败）若省略该字段，JS 侧是 undefined，`!undefined === true` 会
    误触发渲染（本轮回归：未认证页面渲染出了链时间）。所以早退 payload 必须
    显式带 chain_meta_missing=true，且不带任何具体链时间字段。
    """
    from schwab_api.store import TokenStore

    store = TokenStore(str(tmp_path / "tokens.db"))
    config = make_config(app_key=None, app_secret=None)  # 无凭据，但保留 token 库
    with TestClient(create_app(config=config, store=store)) as c:
        unauth = c.get("/api/v1/status").json()
        assert unauth["authenticated"] is False
        assert unauth["credentials_configured"] is False
        assert unauth["chain_meta_missing"] is True  # 始终存在，未认证即 true
        assert not [k for k in unauth if k.startswith("chain_") and k != "chain_meta_missing"]

        store.write(make_row())
        started = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=3)
        store.write_chain_started_at(started)
        # F6 场景：无凭据 + 有 token + 有链元数据 -> 接口必须返回链时间供页面展示
        payload = c.get("/api/v1/status").json()
        assert payload["credentials_configured"] is False
        assert payload["chain_meta_missing"] is False
        assert payload["chain_started_at"] == started.isoformat()
        assert payload["chain_expires_at"] == (started + datetime.timedelta(days=7)).isoformat()
        assert c.post("/api/v1/auth/start").status_code == 503  # 补齐凭据前无法重授权


def test_chain_meta_missing_true_when_store_read_fails(client, store, monkeypatch):
    """store 读取失败的早退路径同样必须带 chain_meta_missing=true。"""

    def boom():
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(store, "read", boom)
    payload = client.get("/api/v1/status").json()
    assert payload["store_error"] == "disk on fire"
    assert payload["chain_meta_missing"] is True
    assert "chain_expires_at" not in payload


def test_chain_countdown_fields_present_in_status_payload(client, store):
    """端到端：页面 JS 读到的 status 必须带链倒计时字段（而非只在 HTML 里引用）。"""
    store.write(make_row())
    store.write_chain_started_at(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=5))
    payload = client.get("/api/v1/status").json()
    assert payload["chain_meta_missing"] is False
    assert payload["chain_expiring_soon"] is True  # 进入预警窗口，页面走黄色预警分支
    for field in ("chain_started_at", "chain_expires_at", "chain_age_seconds", "chain_remaining_seconds"):
        assert field in payload


def test_chain_countdown_fields_absent_when_no_meta(client, store):
    """无元数据：status 仅带 chain_meta_missing=true，页面据此跳过链到期行。"""
    store.write(make_row())
    payload = client.get("/api/v1/status").json()
    assert payload["chain_meta_missing"] is True
    assert "chain_expires_at" not in payload
    assert "chain_remaining_seconds" not in payload
