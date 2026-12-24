# Security Policy

## Reporting a vulnerability / abuse

Open a private security advisory on GitHub (Security → Report a vulnerability), or contact the maintainer listed in the repo profile. Please do not open a public issue for credential leaks, sandbox escapes, or findings that could be used to target third parties.

## Scope of responsible use

browserkit automates real browsers with fingerprint customisation, proxy rotation, and optional captcha solving. These capabilities are provided strictly for:

- sites you own or operate, and your own accounts;
- QA / accessibility / privacy testing;
- permitted data collection that complies with the target's terms and applicable law.

Not allowed: using the project to bypass access controls of third-party services, attack accounts, evade paywalls, or send unsolicited traffic. Maintainers may decline issues/PRs whose sole purpose is targeting a specific third-party site's protections.

## Credentials

The repository never contains API keys. Captcha provider keys live in each provider's own `config/` directory; browser profiles, cookies, exported login state, and proxy credentials live under `data/` and `config/profiles.json`, both git-ignored.

## Privacy vault (v1.11)

`data/privacy_vault.json` is git-ignored and encrypted with Windows DPAPI when available. Under the default untrusted mode, agent-visible replies only expose salted-hash references such as `<bk:api_key:sk-***:h=...>`; raw values are expanded only at runtime by `fill/type/cookies/fetch/download/inject` and are never returned by a `get/reveal` command. This is a plaintext-visibility guardrail, not an anti-exfiltration or sandbox system: screenshots, downloaded file contents, and real page actions are outside text filtering. Origin binding, TTL, one-time references, and related anti-leak policies are reserved as no-op hooks until separately tested.