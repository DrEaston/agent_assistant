# Studio #381 provider decision packet

Checked December 24, 2026. This packet compares only the bounded, text-only Kitchen and Trainer route. No provider
was called, no credential was created, and production remains disabled.

## Recommendation

Use **OpenAI `gpt-6-luna`** for the guarded pilot, but only after Curtis confirms that his API account exposes a
$1 project limit and a $1 limit on the dedicated key. OpenAI documents organization, project, and API-key hard spend
limits, while warning that enforcement can lag and recorded spend can slightly exceed the setting. That is the
smallest credential blast radius of the candidates, and Dieter's atomic reservation remains the authoritative
zero-overage application boundary. If those key controls are not available on the account, do not enable the route.

The alternative is **Gemini 3.5 Flash-Lite** through Vertex AI or the Gemini API. It fits Cloud Run naturally, but
ordinary Google Cloud budgets are alerts rather than caps. Gemini project spend caps and prepaid billing improve the
position, yet published guidance describes reporting/enforcement delay. That is weaker protection for a stolen
credential, so it is not the first choice for this pilot.

## Comparison

| | OpenAI `gpt-6-luna` | Gemini 3.5 Flash-Lite |
|---|---|---|
| Standard text price | $0.05/M input, $0.25/M output | $0.30/M input, $2.50/M output on Vertex AI global |
| Dieter bounded turn | 4,000 input and 500 output tokens; at most $0.000325, rounded up to a $0.000650 reservation | Same token bounds would cost at most $0.00245 |
| Approximate turns under $1 | 1,538 at the conservative Dieter reservation; about 3,076 at the listed maximum actual cost | About 408 at the listed maximum actual cost |
| External containment | Organization, project, and key hard spend limits; prepaid credits; auto-reload can be off. Enforcement is not instantaneous and may slightly exceed a limit. | Project spend caps/prepay exist for Gemini API accounts. Normal Cloud Billing budgets only alert, and cost reporting can lag. Keys must be restricted to the selected API/project. |
| Usage evidence | Response usage provides input and output token counts; missing or malformed usage now consumes the full reservation. | Response usage metadata provides token counts; an adapter would apply the same fail-closed rule. |
| Cloud Run/region | HTTPS API reachable from Cloud Run; regional processing costs extra where selected. | Native Google Cloud access; global and non-global endpoints have different prices. |
| Retention | API data is governed by OpenAI's API data controls; verify the account's selected retention before enabling. | Paid Gemini service data is not used to improve products; Google may retain data for abuse monitoring under its terms. |
| Latency | No official 1–3 second guarantee found for Dieter's prompt shape. Measure cold and warm requests in the guarded pilot. | No official 1–3 second guarantee found for Dieter's prompt shape. Measure cold and warm requests in the guarded pilot. |

Price sources: [OpenAI API pricing](https://platform.openai.com/pricing/),
[Gemini platform pricing](https://cloud.google.com/model-garden/pricing).
Limit sources: [OpenAI usage and spend limits](https://help.openai.com/en/articles/6614457-troubleshooting-api-usage-and-spend-limits),
[OpenAI prepaid billing](https://help.openai.com/en/articles/8264644-setting-up-and-managing-prepaid-api-billing), and
[Google Cloud budgets](https://docs.cloud.google.com/billing/docs/how-to/budgets).

## Disabled adapter and failure behavior

The existing Studio #355 adapter is reused. The server fixes the provider, model, token bounds, price version,
Kitchen/Trainer allowlist, $0.05 personal allowance, and $1 aggregate allowance. It is disabled by default and will
not construct a client without both explicit enablement and a credential. Tests use a fake client and make no
network calls.

Every request reserves its worst-case cost before the provider call. A timeout, cancellation, empty answer, wrong
model, missing or malformed usage, or usage above the reservation consumes the full reservation. Duplicate
settlement is idempotent, and simultaneous last-dollar requests serialize against the same ledger. There is no
automatic provider, model, subscription, or laptop fallback.

## External setup after Curtis chooses

Nothing here authorizes these steps. For an OpenAI pilot, Curtis would:

1. Confirm the account offers project and API-key hard spend controls, and choose whether a minimum prepaid purchase
   above the approved $1 ceiling is acceptable. OpenAI currently documents a $5 minimum prepaid purchase.
2. Create a dedicated project and restricted key, set both project and key limits to $1, turn auto-reload off, and
   add alerts below $1.
3. Put the key in the existing secret system and enable the route only after the controls are independently checked.

Disable by turning off the route, then revoke the dedicated key. Rotation creates a new restricted key, updates the
secret, verifies the route remains disabled, revokes the old key, and only then re-enables the pilot.

The recommendation deliberately does not claim an exact provider-side zero-overage guarantee: both vendors disclose
enforcement delay. Dieter's reservation prevents knowingly admitting work above $1, while the dedicated provider
limit and key contain credential theft as closely as the provider permits. Curtis must explicitly accept that
residual risk before any paid call.
