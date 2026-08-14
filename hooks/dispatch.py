#!/usr/bin/env python3
"""Cross-platform decision context hook dispatcher.

The core logic is shared by Claude Code, Codex, and Cursor. The adapters only
select an event and the output protocol required by the host.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

DECISIONS_FILE = "docs/decisions.md"
STATE_FILE = ".decision-hooks/state.json"
MAX_CONTEXT_CHARS = 1800
MAX_SUMMARY_CHARS = 800
SECTIONS = {
    "architecture": "## 🏛 架构决策",
    "stack": "## 🔧 技术选型",
    "requirement": "## 📋 需求变更",
}
CATEGORY_KEYWORDS = {
    "architecture": ("架构", "重构", "模块划分", "分层", "解耦", "依赖", "接口设计", "状态管理", "路由", "鉴权", "认证"),
    "stack": ("技术选型", "选型", "框架", "数据库", "缓存", "部署", "检索", "语义", "向量", "embedding", "orm", "迁移", "采用", "改用", "替换为", "切换到"),
    "requirement": ("需求变更", "版本规划", "里程碑", "路线图", "优先级", "范围", "阶段", "迭代", "新增需求", "用户角色", "权限"),
}
DECISION_KEYWORDS = tuple({word for words in CATEGORY_KEYWORDS.values() for word in words} | {"方案", "决策", "确定", "最终方案"})
STRONG_SIGNALS = ("决定采用", "最终决定", "方案确定", "敲定", "我们选", "改为", "改用", "推翻", "放弃", "替换为", "切换到", "重新设计")
CHANGE_KEYWORDS = ("变更", "调整", "修改", "推翻", "替换", "放弃", "回退", "改用", "改为", "换成", "切换", "回滚")


def load_input() -> dict:
    try:
        value = json.loads(sys.stdin.read() or "{}")
        return value if isinstance(value, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def event_name(data: dict) -> str:
    value = sys.argv[1] if len(sys.argv) > 1 else str(data.get("hook_event_name", ""))
    return value.split(":", 1)[-1]


def host_name(data: dict, event: str) -> str:
    raw = sys.argv[1] if len(sys.argv) > 1 else ""
    if raw.startswith("claude:"):
        return "claude"
    if raw.startswith("codex:"):
        return "codex"
    if raw.startswith("cursor:"):
        return "cursor"
    if data.get("workspace_roots") or event.lower() in {"beforesubmitprompt", "afteragentresponse"}:
        return "cursor"
    if event.lower() in {"userpromptsubmit", "stop"} and data.get("cursor_version") is not None:
        return "cursor"
    return "claude" if event[:1].isupper() else "codex"


def root_dir(data: dict) -> Path:
    roots = data.get("workspace_roots")
    value = roots[0] if isinstance(roots, list) and roots else data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    return Path(value).expanduser().resolve()


def load_state(root: Path) -> dict:
    try:
        value = json.loads((root / STATE_FILE).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(root: Path, state: dict) -> None:
    try:
        path = root / STATE_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def message_text(message: object) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text")
    return ""


def is_real_user(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    message = entry.get("message", entry)
    if not isinstance(message, dict) or message.get("role") != "user":
        return False
    text = message_text(message).strip()
    return bool(text) and not text.startswith("<") and "system-reminder" not in text and not text.startswith("Caveat:")


def transcript_turn(transcript: object) -> tuple[str, str]:
    if not isinstance(transcript, str) or not transcript:
        return "", ""
    messages: list[tuple[str, str, dict]] = []
    try:
        lines = Path(transcript).read_text(encoding="utf-8").splitlines()
    except OSError:
        return "", ""
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = entry.get("message", entry) if isinstance(entry, dict) else {}
        if not isinstance(message, dict):
            continue
        role = message.get("role") or (entry.get("type") if isinstance(entry, dict) else "")
        text = message_text(message)
        if role and text:
            messages.append((str(role), text, entry))
    start = next((i for i in range(len(messages) - 1, -1, -1) if is_real_user(messages[i][2])), None)
    if start is None:
        return "", ""
    turn = messages[start:]
    return "\n".join(text for role, text, _ in turn if role == "user"), "\n".join(text for role, text, _ in turn if role == "assistant")


def recent_context(root: Path) -> str:
    path = root / DECISIONS_FILE
    if not path.exists():
        return "[项目决策上下文] 暂无已归档决策。"
    blocks = re.findall(r"^### .+?(?=^### |^## |\Z)", path.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
    summary = "\n\n".join(blocks[:5]).strip()
    if not summary:
        return "[项目决策上下文] 暂无已归档决策。"
    if len(summary) > MAX_CONTEXT_CHARS:
        summary = summary[:MAX_CONTEXT_CHARS].rstrip() + "\n…（已截断，完整历史见 docs/decisions.md）"
    return "[项目决策上下文] 以下是本项目最近的决策记录，请避免与既有决策冲突：\n\n" + summary


def classify(user: str, assistant: str) -> tuple[str, bool, list[str]] | None:
    combined = f"{user}\n{assistant}".lower()
    matched = sorted({word for word in DECISION_KEYWORDS if word.lower() in combined})
    if not any(signal.lower() in combined for signal in STRONG_SIGNALS) and len(matched) < 2:
        return None
    scores = {category: sum(word.lower() in combined for word in words) for category, words in CATEGORY_KEYWORDS.items()}
    category = max(scores, key=scores.get)
    changed = any(word.lower() in combined for word in CHANGE_KEYWORDS)
    return category, changed, matched


def ensure_sections(path: Path) -> str:
    content = path.read_text(encoding="utf-8") if path.exists() else "# 决策记录\n"
    if all(header in content for header in SECTIONS.values()):
        return content
    content = content.rstrip() + "\n\n" + "\n\n".join(header + "\n\n<!-- 当前暂无记录。 -->" for header in SECTIONS.values()) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return content


def archive(root: Path, data: dict) -> str | None:
    if data.get("stop_hook_active") or data.get("status") in {"aborted", "error"}:
        return None
    user, assistant = transcript_turn(data.get("transcript_path"))
    user = user or str(data.get("prompt") or "")
    assistant = assistant or str(data.get("last_assistant_message") or data.get("text") or "")
    if not user:
        return None
    state = load_state(root)
    fingerprint = hashlib.sha1(user.encode("utf-8")).hexdigest()
    if state.get("last_user_fingerprint") == fingerprint:
        return None
    decision = classify(user, assistant)
    if decision is None:
        state["last_user_fingerprint"] = fingerprint
        save_state(root, state)
        return None
    category, changed, matched = decision
    path = root / DECISIONS_FILE
    content = ensure_sections(path)
    header = SECTIONS[category]
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    summary = assistant.strip() or "（本轮未提取到决策摘要，可手动补充）"
    if len(summary) > MAX_SUMMARY_CHARS:
        summary = summary[:MAX_SUMMARY_CHARS].rstrip() + "\n…（已截断，完整内容见对话记录）"
    session = str(data.get("session_id") or data.get("conversation_id") or "unknown")[:8]
    entry = "\n".join([
        f"### {'🔄 决策变更' if changed else '📋 新决策'} — {timestamp}", "",
        f"- **分类**：{category}", f"- **会话**：`{session}`",
        f"- **关键词**：{'、'.join(matched) if matched else '强信号'}", "- **决策摘要**：", "", summary, "", "---", "",
    ])
    section_start = content.index(header) + len(header)
    section_end = content.find("\n## ", section_start)
    if section_end == -1:
        section_end = len(content)
    marker = "<!-- 当前暂无记录。 -->"
    marker_at = content.find(marker, section_start, section_end)
    insert_at = marker_at if marker_at != -1 else section_start
    if marker_at != -1:
        content = content[:insert_at] + entry + content[insert_at + len(marker):]
    else:
        content = content[:insert_at] + "\n\n" + entry + content[insert_at:]
    path.write_text(content.rstrip() + "\n", encoding="utf-8")
    state.update({"last_user_fingerprint": fingerprint, "last_archived_at": datetime.now().isoformat(timespec="seconds")})
    save_state(root, state)
    return f"✅ 已将{'决策变更' if changed else '新决策'}归档到 docs/decisions.md（匹配：{'、'.join(matched) if matched else '强信号'}）"


def commit_decisions(root: Path, data: dict) -> str | None:
    path = root / DECISIONS_FILE
    if not path.exists():
        return None
    try:
        root = Path(subprocess.check_output(["git", "-C", str(root), "rev-parse", "--show-toplevel"], text=True, stderr=subprocess.DEVNULL).strip())
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--", DECISIONS_FILE], capture_output=True, text=True, check=False)
        if status.returncode != 0 or not status.stdout.strip():
            return None
        subprocess.run(["git", "-C", str(root), "add", "--", DECISIONS_FILE], check=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        subprocess.run(["git", "-C", str(root), "commit", "-m", f"docs: archive decisions ({stamp})", "--", DECISIONS_FILE], check=True)
        return "✅ 已将 docs/decisions.md 提交到 Git"
    except (OSError, subprocess.SubprocessError):
        return None


def emit(data: object, host: str) -> None:
    if host == "cursor" or host == "codex":
        print(json.dumps(data, ensure_ascii=False))
    elif isinstance(data, str):
        print(data)


def main() -> None:
    data = load_input()
    event = event_name(data)
    host = host_name(data, event)
    root = root_dir(data)
    normalized = event.lower().replace("_", "")
    if normalized in {"prompt", "userpromptsubmit", "beforesubmitprompt", "sessionstart", "sessionstart"}:
        context = recent_context(root)
        emit({"continue": True, "additional_context": context} if host == "codex" else {"additionalContext": context} if host == "cursor" else context, host)
    elif normalized in {"stop"}:
        message = archive(root, data)
        if message and host == "claude":
            emit(message, host)
        elif message and host == "cursor":
            commit_decisions(root, data)
        emit({}, host)
    elif normalized in {"sessionend"}:
        message = commit_decisions(root, data)
        if message and host == "claude":
            emit(message, host)
        elif host == "cursor":
            emit({}, host)
    elif normalized in {"afteragentresponse"}:
        emit({}, host)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"[decision-hooks] {error}", file=sys.stderr)
        emit({}, host_name({}, sys.argv[1] if len(sys.argv) > 1 else ""))
