"""Claude CLI/MCP configuration and streamed response parsing."""
import json
import math
from dataclasses import dataclass, field

from workfolio import config


def make_mcp_config(cdp_port: int) -> dict:
    """Build MCP config dict for a specific CDP port."""
    return {
        "mcpServers": {
            "playwright": {
                "command": "npx",
                "args": [
                    "@playwright/mcp@latest",
                    f"--cdp-endpoint=http://localhost:{cdp_port}",
                    f"--viewport-size={config.DEFAULTS['viewport']}",
                ],
            },
            "gmail": {
                "command": "npx",
                "args": ["-y", "@gongrzhe/server-gmail-autoauth-mcp"],
            },
        }
    }


def claude_command(model, mcp_config_path, dry_run=False):
    blocked = [
        "draft_email", "modify_email", "delete_email", "download_attachment",
        "batch_modify_emails", "batch_delete_emails", "create_label", "update_label", "delete_label",
        "get_or_create_label", "list_email_labels", "create_filter", "list_filters", "get_filter", "delete_filter",
    ]
    if dry_run:
        blocked.append("send_email")
    return ["claude", "--model", model, "-p", "--mcp-config", str(mcp_config_path),
            "--permission-mode", "bypassPermissions", "--no-session-persistence", "--disallowedTools",
            ",".join("mcp__gmail__" + name for name in blocked), "--output-format", "stream-json", "--verbose", "-"]


@dataclass
class AgentEvent:
    kind: str
    text: str


@dataclass
class AgentOutput:
    text_parts: list[str] = field(default_factory=list)
    terminal_output: str = ""
    agent_error: bool = False
    has_result: bool = False
    reported_cost: float | None = None
    stats: dict = field(default_factory=dict)

    @property
    def text(self):
        return "\n".join(self.text_parts)

    def feed(self, line):
        """Parse one stream message; only the terminal result controls its outcome."""
        line = line.strip()
        if not line:
            return []
        try:
            message = json.loads(line)
        except ValueError:
            self.text_parts.append(line)
            return [AgentEvent("text", line)]
        if not isinstance(message, dict):
            return []
        if message.get("type") == "result":
            self.has_result = True
            self.agent_error = bool(message.get("is_error"))
            text = message.get("result", "")
            self.terminal_output = text if isinstance(text, str) else ""
            self.text_parts.append(self.terminal_output)
            amount = message.get("total_cost_usd")
            if isinstance(amount, (int, float)) and not isinstance(amount, bool) and math.isfinite(amount) and amount >= 0:
                self.reported_cost = amount
            usage = message.get("usage") or {}
            usage = usage if isinstance(usage, dict) else {}
            self.stats = {"input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0),
                          "cache_read": usage.get("cache_read_input_tokens", 0),
                          "cache_create": usage.get("cache_creation_input_tokens", 0),
                          "cost_usd": self.reported_cost or 0, "turns": message.get("num_turns", 0)}
            return []
        envelope = message.get("message")
        if message.get("type") != "assistant" or not isinstance(envelope, dict):
            return []
        blocks = envelope.get("content")
        if not isinstance(blocks, list):
            return []
        events = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                self.text_parts.append(block["text"])
                events.append(AgentEvent("text", block["text"]))
            elif block.get("type") == "tool_use":
                name = str(block.get("name", "")).replace("mcp__playwright__", "").replace("mcp__gmail__", "gmail:")
                value = block.get("input")
                value = value if isinstance(value, dict) else {}
                detail = str(value.get("url") or value.get("element") or value.get("text") or "")[:60]
                events.append(AgentEvent("tool", f"{name} {detail}".strip()))
        return events
