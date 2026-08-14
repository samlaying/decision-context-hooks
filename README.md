# Decision Context Hooks

一个跨 Claude Code、Codex 和 Cursor 的项目决策上下文 hook。

它把最近的 `docs/decisions.md` 决策记录注入下一轮对话，并在回合结束时根据用户消息和助手回复自动归档新决策或决策变更。

## 支持的平台

| 平台 | 配置 | 支持事件 |
|---|---|---|
| Claude Code | `.claude/settings.json` | `UserPromptSubmit`、`Stop`、`SessionEnd` |
| Codex | `.codex/hooks.json` | `SessionStart`、`UserPromptSubmit`、`Stop` |
| Cursor | `.cursor/hooks.json` | `beforeSubmitPrompt`、`sessionStart`、`afterAgentResponse`、`stop`、`sessionEnd` |

三套配置都调用同一个 `hooks/dispatch.py`。运行时会按宿主协议输出纯文本或 JSON。

## 安装到项目

把以下内容复制到目标项目根目录：

```text
.claude/settings.json
.codex/hooks.json
.cursor/hooks.json
hooks/dispatch.py
```

如果只使用一个平台，只需要复制对应配置和 `hooks/dispatch.py`。

## 行为

- 提问前读取 `docs/decisions.md` 最近五条记录并注入上下文。
- 停止时读取最近一轮 transcript，并按架构、技术选型或需求变更分类。
- 使用用户消息指纹去重。
- 状态写入 `.decision-hooks/state.json`，不会污染决策正文。
- Claude Code 的 `SessionEnd` 和 Cursor 的结束事件只提交 `docs/decisions.md`，不会 push。
- Codex 当前配置不执行自动 Git 提交，因为 Codex 没有统一可用的 `SessionEnd` 事件。
- 任何异常都只写 stderr 并以成功结果返回，不阻塞宿主。

## 决策识别

强决策表达（如“决定采用”“改为”“替换为”）会直接触发归档；否则至少匹配两个决策关键词才会归档。关键词和分类规则集中在 `hooks/dispatch.py` 中，可按项目语言调整。

## 安全边界

自动提交仅限 `docs/decisions.md`。脚本不执行 push、不修改 Git 配置、不提交其他文件。

## License

MIT
