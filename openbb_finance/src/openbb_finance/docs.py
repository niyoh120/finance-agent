"""Documentation generator driven purely by ``api.list_commands`` / ``api.describe``.

Writes two artefacts:

- ``openbb-agent-cli/README.md``: the command reference table and the
  per-command parameter tables inside marked generated sections (everything
  outside the markers stays hand-written, e.g. the ``batch`` section);
- ``skills/openbb-agent-cli/references/fields.md``: the TradingView StockField
  catalogue from ``describe("equity.screener")["reference"]``.

The generator never inspects Fetchers directly, so a newly registered command
appears in the docs with no generator change.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openbb_finance import api

BEGIN = "<!-- BEGIN GENERATED: {key} -->"
END = "<!-- END GENERATED: {key} -->"

COMMAND_TABLE_KEY = "commands"
COMMAND_DETAILS_KEY = "details"
FIELDS_KEY = "fields"


def _replace_section(text: str, key: str, body: str) -> str:
    begin, end = BEGIN.format(key=key), END.format(key=key)
    if begin not in text or end not in text:
        raise ValueError(f"generated section {key!r} markers not found")
    head, rest = text.split(begin, 1)
    _, tail = rest.split(end, 1)
    return f"{head}{begin}\n{body.rstrip()}\n{end}{tail}"


def _fmt_default(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "`[" + ", ".join(str(item) for item in value) + "]`"
    return f"`{value}`"


def _fmt_type(param: dict[str, Any]) -> str:
    kind = param["type"]
    if kind == "str" and param["name"] in ("filters", "fields", "extra_filters"):
        return "JSON"
    return kind  # pipe escaping happens once, in _fmt_row


def _fmt_row(cells: list[str]) -> str:
    return "| " + " | ".join(cell.replace("\n", " ").replace("|", "\\|") for cell in cells) + " |"


def render_command_table() -> str:
    lines = ["| 命令 | 说明 |", "| :--- | :--- |"]
    for entry in api.list_commands():
        flags = []
        if entry["dynamic_schema"]:
            flags.append("动态列")
        if entry["keep_empty_strings"]:
            flags.append("保留空串")
        summary = entry["summary"] + (f"（{'，'.join(flags)}）" if flags else "")
        lines.append(_fmt_row([f"`{entry['name']}`", summary]))
    return "\n".join(lines)


def render_command_details() -> str:
    out: list[str] = []
    for entry in api.list_commands():
        name = entry["name"]
        described = api.describe(name)
        out.append(f"### `{name}`")
        out.append("")
        out.append(described["summary"])
        out.append("")
        if described.get("notes"):
            for note in described["notes"]:
                out.append(f"- {note}")
            out.append("")
        out.append("| 参数 | 类型 | 必填 | 默认值 | 说明 |")
        out.append("| :--- | :--- | :--- | :--- | :--- |")
        for param in described["params"]:
            out.append(
                _fmt_row(
                    [
                        f"`--{param['name'].replace('_', '-')}`",
                        _fmt_type(param),
                        "是" if param["required"] else "否",
                        _fmt_default(param.get("default")) if not param["required"] else "—",
                        param["description"],
                    ]
                )
            )
        out.append("")
        if not described["dynamic_schema"]:
            out.append("返回字段：")
            out.append("")
            out.append("| 字段 | 类型 | 说明 |")
            out.append("| :--- | :--- | :--- |")
            for field in described["fields"]:
                out.append(_fmt_row([f"`{field['name']}`", field["type"], field["description"]]))
            out.append("")
        else:
            out.append("返回字段由查询决定（动态列）。")
            out.append("")
    return "\n".join(out)


def render_fields_reference() -> str:
    described = api.describe("equity.screener")
    reference = described.get("reference") or {}
    fields = reference.get("fields", [])
    lines = [
        "# TradingView StockField 字段目录",
        "",
        f"> 由 `openbb_finance.docs` 生成（tvscreener {reference.get('tvscreener_version', '?')}，"
        f"共 {len(fields)} 个字段）。",
        "> 字段名可直接用于 `equity.screener` 的 `--filters` / `--fields`；"
        "运行时可用 `equity.screener.fields --search <关键词>` 模糊查找。",
        "",
        "| 字段名 | 显示名 |",
        "| :--- | :--- |",
    ]
    for field in fields:
        lines.append(_fmt_row([f"`{field['name']}`", field["label"]]))
    return "\n".join(lines)


def generate(readme_path: Path, fields_path: Path) -> None:
    """Regenerate the marked README sections and the fields reference file."""
    readme = readme_path.read_text(encoding="utf-8")
    readme = _replace_section(readme, COMMAND_TABLE_KEY, render_command_table())
    readme = _replace_section(readme, COMMAND_DETAILS_KEY, render_command_details())
    readme_path.write_text(readme, encoding="utf-8")
    fields_path.write_text(render_fields_reference() + "\n", encoding="utf-8")


if __name__ == "__main__":  # pragma: no cover - manual maintenance entry point
    _root = Path(__file__).resolve().parents[3]
    generate(
        _root / "openbb-agent-cli" / "README.md", _root / "skills" / "openbb-agent-cli" / "references" / "fields.md"
    )
    print("generated: openbb-agent-cli/README.md sections + skills/openbb-agent-cli/references/fields.md")
