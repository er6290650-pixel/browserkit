"""Console-script entry for MCP stdio server: `browserkit-mcp` == `bk mcp`."""
from .cli import main


def run():
    main(["mcp"])