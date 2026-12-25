"""ChatGPT plugin review requires explicit read-only annotations on every tool."""

import asyncio

import server


def test_every_tool_is_annotated_read_only():
    tools = asyncio.run(server.mcp.list_tools())
    assert tools, "MCP server registered no tools"
    missing = []
    for tool in tools:
        name = getattr(tool, "name", "<unnamed>")
        annotations = getattr(tool, "annotations", None)
        if annotations is None:
            missing.append(name)
            continue
        read_only = getattr(annotations, "readOnlyHint", None)
        destructive = getattr(annotations, "destructiveHint", None)
        open_world = getattr(annotations, "openWorldHint", None)
        if read_only is not True or destructive is not False or open_world is not False:
            missing.append(
                f"{name}: readOnlyHint={read_only} destructiveHint={destructive} openWorldHint={open_world}"
            )
    assert not missing, missing
