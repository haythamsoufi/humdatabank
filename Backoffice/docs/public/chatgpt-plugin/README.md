# IFRC Network Databank — ChatGPT plugin

Canonical files for the official ChatGPT plugin.

The plugin uses a skill for workflows and the public MCP server for Databank tools.

| File | Use in ChatGPT |
|------|----------------|
| [`plugin/`](plugin/) | Uploadable plugin ZIP root (`plugin.json`, `mcp.json`, skill, icon) |
| [`plugin/skills/ifrc-network-databank/SKILL.md`](plugin/skills/ifrc-network-databank/SKILL.md) | Skill instructions (when to use the plugin and which tools to call) |
| [`plugin/skills/ifrc-network-databank/references/operator-guide.md`](plugin/skills/ifrc-network-databank/references/operator-guide.md) | Full workflows; keep in sync with [`instructions.md`](instructions.md) |
| [`plugin/mcp.json`](plugin/mcp.json) | Public MCP server `https://databank.ifrc.org/mcp`, auth `none` |
| [`plugin/assets/icon.svg`](plugin/assets/icon.svg) | Square listing and composer icon |
| [`instructions-core.md`](instructions-core.md) | Maintainer copy of the skill body |
| [`instructions.md`](instructions.md) | Maintainer copy of the operator guide |
| [`profile.md`](profile.md) | Listing name, descriptions, starter prompts |
| [`openapi.yaml`](openapi.yaml) | Public HTTP API schema used by the MCP server |
| [`../../../../humanitarian-databank-mcp/README.md`](../../../../humanitarian-databank-mcp/README.md) | MCP server used by ChatGPT, Claude, and Cursor |

**MCP (production):** `https://databank.ifrc.org/mcp`  
**Short link:** `https://databank.ifrc.org/gpt` → `CHATGPT_PLUGIN_URL`  
**Plugin listing:** `https://chatgpt.com/plugins/plugin_85079c7af988819192d236de74bfe58a`  
**Privacy:** `https://databank.ifrc.org/privacy`  
**Terms:** `https://databank.ifrc.org/terms`  
**Support:** `https://databank.ifrc.org/support`  
**Review demo:** `https://databank.ifrc.org/chatgpt-plugin/review-demo.mp4` (upload at `/admin/chatgpt-plugin/review-demo`; stored with other uploads, not in git)

The listing above is the current ChatGPT plugin draft. It is skills-only and does not yet include the MCP server. Upload a new ZIP of [`plugin/`](plugin/) so the plugin gets `mcp.json` in the first package. OpenAI currently does not allow adding an MCP server to an existing skills-only plugin.

## Readiness

| Piece | Status |
|-------|--------|
| Public MCP server, no auth, streamable HTTP | Ready at `/mcp` |
| Skill + operator guide using MCP tool names | Ready in `plugin/` |
| Plugin manifest, listing copy, review cases, icon | Ready in `plugin/` |
| Upload ZIP | Build `ifrc-network-databank-plugin.zip` from the contents of `plugin/` |
| MCP tool annotations (`readOnlyHint`, `destructiveHint`, `openWorldHint`) | Added in `humanitarian-databank-mcp/server.py`; production `/mcp` still needs that deploy |
| Privacy, terms, support pages | Ready in repo; production needs a Backoffice deploy |
| Domain verification `/.well-known/openai-apps-challenge` | Production and staging default to the portal token; **Deploy to Webapp** also writes `OPENAI_APPS_CHALLENGE` on the App Service |
| Demo recording URL (`review.demo_recording_url`) | `https://databank.ifrc.org/chatgpt-plugin/review-demo.mp4` after a System Manager uploads the MP4 at `/admin/chatgpt-plugin/review-demo`. The file is stored with other uploads so it survives a redeploy. Local fallback: `instance/chatgpt-plugin/review-demo.mp4` or `CHATGPT_PLUGIN_REVIEW_DEMO_PATH`. |

## When to update

Update these files whenever you change public integration endpoints under `/api/v1/public/*`, slim `/data` behaviour, MCP tools, or product guidance for FDRS / UPR / documents. After merging to `main`:

1. Redeploy Backoffice if routes or listing pages changed.
2. Redeploy the MCP server if tools, annotations, or server instructions changed.
3. Copy [`instructions.md`](instructions.md) over the plugin operator guide.
4. Upload a new plugin ZIP if the skill, listing, or MCP declaration changed.

## Build and upload

Zip the **contents** of `Backoffice/docs/public/chatgpt-plugin/plugin/` so `plugin.json` sits at the ZIP root:

```powershell
cd Backoffice\docs\public\chatgpt-plugin\plugin
python -c "import zipfile, pathlib; root=pathlib.Path('.'); z=zipfile.ZipFile('../ifrc-network-databank-plugin.zip','w',zipfile.ZIP_DEFLATED); [z.write(p, p.relative_to(root).as_posix()) for p in root.rglob('*') if p.is_file()]; z.close()"
```

The ZIP must contain:

- `plugin.json`
- `mcp.json`
- `skills/ifrc-network-databank/SKILL.md`
- `skills/ifrc-network-databank/references/operator-guide.md`
- `assets/icon.svg`

Then in ChatGPT: **Plugins → Upload plugin**. Include `mcp.json` in the first ZIP. A skills-only plugin cannot gain an MCP server later.

Workspace alternative: connect the MCP server at `https://databank.ifrc.org/mcp` with authentication **No authentication**, then add the skill.

## ChatGPT setup checklist

1. Upload [`plugin/`](plugin/) or connect the MCP server above.
2. Confirm the discovered tools match the MCP README table.
3. Confirm every tool is annotated read-only, non-destructive, and not open-world.
4. Install the plugin, mention it with `@`, and run the starter prompts in [`profile.md`](profile.md).
5. Check that answers cite document title + page, and that they do not cite the operator guide.
6. After publication, set `CHATGPT_PLUGIN_URL` to the published `https://chatgpt.com/plugins/...` listing URL so `/gpt` keeps working.

### Skill cites the operator guide

If a reply lists `operator-guide.md`, `instructions.md`, or “knowledge file” as a source:

1. Re-upload the skill and operator guide together.
2. Keep the **Sources** rules in [`instructions-core.md`](instructions-core.md) and the operator guide.

## Related repo docs

- Public API skill (Cursor): [`.cursor/skills/humanitarian-databank-api/SKILL.md`](../../../../.cursor/skills/humanitarian-databank-api/SKILL.md)
- FDRS reporting context: [`data-reporting/data-guidance-fdrs.md`](../../data-reporting/data-guidance-fdrs.md)
- UPR reporting context: [`data-reporting/data-guidance-upr.md`](../../data-reporting/data-guidance-upr.md) (host National Society) and [`data-reporting/data-guidance-upr-pns.md`](../../data-reporting/data-guidance-upr-pns.md) (Participating National Societies)
- Public privacy notice: [`privacy-policy.md`](../privacy-policy.md)
- Public terms: [`terms.md`](../terms.md)
- Public support: [`support.md`](../support.md)
