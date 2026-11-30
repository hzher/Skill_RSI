# Claude Code CLM 插件

使用 Skill RSI 的 Claude 采集入口启动原生 CLI，在此次会话加载 `skill-rsi-clm@1.0.0`。模型通过插件的 MCP 工具选择已完成的历史工具交换，移除其在后续 Messages 请求中的投影，并可留下短记忆。适配器在独立回环端口转发到使用者已配置的 Anthropic Messages 网关。原生 transcript、窗口计数、自动压缩仍由 Claude Code 管理。

在安装了本项目及 Claude CLI 的 Python 3.11+ POSIX 环境运行。配置文件 `clm.json`：

```json
{"clm": true}
```

在父进程中设置已授权的 `ANTHROPIC_BASE_URL`、`ANTHROPIC_API_KEY` 或 `ANTHROPIC_AUTH_TOKEN`。也可以通过配置项 `clm_upstream` 指定上游。远端必须使用 HTTPS，本机测试支持 loopback HTTP。子进程使用为本次启动生成的本地凭据。Claude Code 的 MCP 权限仍由宿主管理。

```sh
skill-rsi collect --host claude_code --project . --config clm.json \
  --prompt '核对笔记中的计量单位，在任务进行中按需整理历史工具结果。' \
  --output /tmp/claude-clm-run-01
```

SessionStart 交付的英文提示词定义于插件 `mcp.py` 的 `PROMPT`。模型通过 `status` 获取编辑版本、可编辑 ID 和序列化字节数，`show` 读取原交换，`edit` 提交 ID 列表和可选替换记忆。权限只覆盖可唯一匹配、全成功、纯工具块组成的历史调用/结果对。保护首条用户输入、包含正文或推理的混合消息、失败结果和最近一次工具交换。编辑必须缩短序列化历史。字节数用于校验编辑，模型 token 预算以实际提供商报告为准。

`clm-events.jsonl` 记录插件加载回调、工具操作、实际写出请求的摘要与字节数、响应状态和结束回执。辅助请求通过原始字节转发。编辑在下一次带本次会话标记的请求生效。为保持单一主会话，此模式禁用 Agent/Task 子代理。原生会话首条消息变化时清空旧编辑。进程结束关闭本次代理，下次 collect 省略 CLM 配置即可运行普通 Claude。用 `--resume UUID` 可接续宿主历史，新进程的 CLM 编辑状态从空开始。

验证命令（仓库根目录）：

```sh
TEST_CLAUDE_BIN="$(command -v claude)" python3 -m unittest discover -s tests/adapters/claude_code -v
```

原生集成测试使用隔离 HOME、真实 Claude CLI 和本地脚本化 Messages 响应，验证插件加载、MCP 调用和下一次实际 HTTP 请求中旧交换消失、记忆出现。测试显式预授权两个合成工具并关闭延迟工具发现；日常使用沿用宿主权限。效果、真实模型的自主使用率和长期收益需要独立评测。
