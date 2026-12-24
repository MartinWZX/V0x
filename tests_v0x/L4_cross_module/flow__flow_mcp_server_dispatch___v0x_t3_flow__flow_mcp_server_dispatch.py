
from v0x.integrations.mcp_server import create_mcp_server
from v0x.infra.privacy_scanner import scan_text_content
srv = create_mcp_server()
assert srv is not None
rep = scan_text_content("def add(a: int, b: int) -> int: return a + b\n", "<sample.py>")
assert rep.passed is True
print("T3_MCP_SERVER_OK", type(srv).__name__)
print("T3_PRIVACY_GATE_OK", rep.passed, len(rep.violations))
