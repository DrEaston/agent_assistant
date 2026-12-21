# User-sponsored AI through Kitchen MCP: readiness note (Studio #326)

Checked December 20, 2026. This is a zero-cost readiness audit. It does not add a connector, OAuth client, UI,
provider call, signup path, or real-user permission.

## Bottom line

**Claude is ready for a small, owner-approved pilot after #318.** Anthropic supports custom remote MCP connectors on
Free, Pro, Max, Ultra, Team, and Enterprise (Free is limited to one). A person connects Dieter's public `/mcp` URL,
signs in to their own Dieter account through OAuth, and Claude does the inference under that person's Claude plan.
Claude can invoke read and write tools, but custom connectors cannot transfer files. Team/Enterprise owners add the
connector for the organization; each member still signs in individually.

**ChatGPT is not presently a general individual-user path.** OpenAI's current custom remote MCP setup is for Business
and Enterprise/Edu workspaces on the web, with an admin/owner creating and publishing the connection. Those custom
servers may expose write actions and use OAuth, but this is not a self-service Plus/Pro route for an arbitrary Kitchen
user. OpenAI's separate, limited preview that lets participating apps use a Plus/Pro user's ChatGPT allowance does not
turn an arbitrary remote MCP server into such an app. Recheck this before a future pilot because plan availability is
changing quickly.

In both viable shapes the direction matters: **the user's Claude or ChatGPT session calls Dieter's tools**. Dieter is
not entitled to call either provider using the person's consumer subscription. No Kitchen backend inference should run
as a fallback. If the external assistant cannot parse a recipe, the operation must stop and explain that it saved
nothing.

Official references:

- Anthropic: [Get started with custom connectors using remote MCP](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)
- Anthropic: [Use connectors to extend Claude's capabilities](https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities)
- OpenAI: [Connecting custom MCP servers in ChatGPT](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)
- OpenAI: [ChatGPT release notes](https://help.openai.com/en/articles/6825453-chatgpt-release-notes)

## What Dieter already has

- `core/connector/oauth.py` implements the required remote OAuth shape: protected-resource and authorization-server
  discovery, PKCE, dynamic client registration, the official Claude and ChatGPT callback allowlist, hashed access and
  refresh tokens, rotation, `offline_access`, and active-account validation on every bearer-token lookup.
- `apps/kitchen/connector.py` checks Kitchen membership during both tool discovery and execution. Removing membership
  therefore blocks a cached, guessed, or direct tool call as well as removing Kitchen tools from a fresh list.
- Kitchen data access is already per-person. The broad synthetic cross-user probe in
  `tests/test_studio_236_kitchen_isolation_probe.py` covers guessed recipe, plan, list, note, share, history, and
  connector calls; `tests/test_studio_170_kitchen_pilot.py` covers immediate connector denial after deactivation.
- Existing useful tools search/read recipes, save private cooking notes, propose reviewed changes, create variations,
  record feedback, recommend recipes/plans, and manage shopping lists. The external assistant supplies the language
  understanding; these paths do not call a paid Dieter model.

The OAuth scope is still the broad word `dieter`, but it is not the effective authorization boundary: account state,
app membership, visible tool checks, per-tool role checks, and per-person object lookups are enforced after the token.
Narrow scopes would improve consent wording and defense in depth; they are not a substitute for these checks.

## Actual gaps

1. **No generic structured recipe-create tool.** The website/import pipeline can create recipes and existing stores
   have the needed title, ingredients, and instructions fields, but the public Kitchen MCP surface does not advertise
   a safe `create recipe draft` operation. Recipe cleanup can work only for an already visible recipe, through the
   reviewed proposal flow. Add a private, review-before-save creation tool in a separate report before claiming
   import-and-save support.
2. **Signup is gated by #318.** Do not invite a non-owner pilot until the approved self-service Kitchen membership
   path and its isolation checks are live. Connector OAuth must not become an alternate signup or approval route.
3. **No file transfer through Claude custom connectors.** A pilot should paste recipe text or a URL into Claude.
   Images/PDF uploads are out of scope unless the provider's supported file path changes and receives a separate
   privacy review.
4. **Consent is coarse.** The broad `dieter` scope is acceptable only for an owner test with the existing effective
   checks. A wider pilot should add Kitchen-specific consent/tool grouping and verify that non-Kitchen app tools are
   absent, not merely denied when called.
5. **Usage boundary needs an explicit regression.** #321/#322 should remain the authority for Dieter-paid AI. A
   future recipe-create tool must be deterministic storage only and must test that no Dieter model/provider fallback
   is invoked.
6. **Domain migration coordination.** Keep `https://askdieter.ai/mcp` and its OAuth discovery/callback behavior working
   through #325. Add `deeter.ai` only after its public origin and redirect policy are deliberately approved; do not
   silently replace the existing endpoint.

## Safe future pilot

1. Wait for #318's membership gate to be live. Use one synthetic or explicitly invited Kitchen-only account, not a
   shared credential.
2. Start with Claude because it supports individual custom connectors. Enter `https://askdieter.ai/mcp`, choose OAuth
   with automatic registration, and sign in as that Kitchen account. Do not create provider credentials.
3. Confirm discovery shows Kitchen tools only; then test search/read, a private note, and a reviewed cleanup proposal.
   Try a guessed cross-user id and revoke membership mid-session; both must remain denied.
4. Paste a small synthetic recipe. Until the separate creation tool exists, Claude may format it for review but must
   say it cannot save a new recipe. No Dieter model fallback and no paid allowance should be consumed.
5. After a separately approved private-draft creation tool exists, test one synthetic text recipe, confirm the exact
   stored fields in Kitchen, revoke the connector, and review authorization/error logs. Expand beyond one person only
   after that evidence is clean.

No app-directory publication is needed for this private Claude pilot. ChatGPT publication and workspace review are
required for its currently supported custom-server route, so it remains a later organizational option rather than the
recommended individual pilot.
