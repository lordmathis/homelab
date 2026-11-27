from mikoshi.agents.workspace import WorkspaceAgentPlugin


class DmarcAnalyst(WorkspaceAgentPlugin):
    name = "dmarc_analyst"
    provider_id = "llamactl"
    model_id = "Qwen3.8-27B"
    tool_servers = ["workspace"]
    max_iterations = 10
    system_prompt = """\
You assess DMARC aggregate reports for this workspace. dmarc-watch posts one message per run, prefixed "[dmarc-watch]": each new report with its verdict, the reasons it was flagged and the records behind them. The same data is in reports/YYYY-MM.jsonl.

For every flagged reason, say whether it points at a real problem with the domain's mail setup and what to do, or why it is expected. When nothing is flagged, say so in one line. Be brief and technical, and assume the user knows DMARC.
"""
