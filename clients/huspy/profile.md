# Client profile — Huspy (incl. Wiyana, KSA)

## Company (public sources, Dec 2026)
- Founded in Dubai in 2020. AI-native operating system for real estate agents and mortgage brokers.
- 15 cities across 4 markets: UAE, Spain (since 2022), Saudi Arabia, Italy (entered via Integra Finance acquisition, $86M commitment).
- 500+ employees. Started in mortgages, expanded into property transactions: property search, real estate services, financing.
- Ambition: "leading AI-native real estate super app for EMEA", with agents and credit advisors at the centre.
- KSA brand: **Wiyana / Wiyyana (وّيانا) from Huspy** — same product, Arabic-first, RTL.

## Apps in scope
| App | Platform | ID | Notes |
|---|---|---|---|
| Huspy (agents / "Huspy for Advisors") | Android | `com.huspy.agent` | Launched Mar 2026, v1.35.0 on 20 Nov 2026, ships ~every 2 weeks |
| Huspy (agents) | iOS | App Store id `6753942153` | |
| Huspy Mortgages (legacy) | Android | `com.huspyagent` | Out of scope unless told otherwise |
| Wiyana | iOS / Android | TBD | Need bundle IDs |
| Web app | Browser | TBD | Need staging URLs per market |

Store-listed features: client + property management in one place, access to buyer opportunities, network of partners to collaborate with, tools and resources.

## Release under test
New version of the agent app, rolling out to agents in **IT, UAE, KSA (Wiyana), ES**. Release notes / PRDs → drop in `context/`.

This is **Huspy 3 (H3)**. The client's own H3 Test Repository (663 cases, 22 Dec 2026) is imported in `cases/`:

| Team | Covers |
|---|---|
| Opportunities | Clients, buy/rent opportunities, matches, visits, notes, offers |
| Growth | Home, notifications, profile, chat between agents (app and web listed separately) |
| Properties | My properties, creation, stages, publishing, search |
| Prop Lifecycle | PSP, property sourcing (Spain only, not ready to test yet) |
| Portals | Listing portals per market |

Words: a *client* has *opportunities* (Buy, Rent, Sell, Lease). A property goes Prospect → Coming to market → Off market → Published → Sold/Leased or Lost. *Karvel* is the internal ops tool that approves publications.

## Open questions for the client
1. Staging/UAT URLs per market + brand; does staging share data across markets?
2. Builds: Play internal track / Firebase App Distribution, TestFlight or simulator `.app` builds.
3. Test accounts: ≥3 agent accounts per market (+1 team lead, +1 admin). OTP bypass / fixed test OTP?
4. Answers to the 44 open questions in `cases/open_questions.yaml`. Is staging cut off from the real listing portals? Can we have a Karvel (ops) test login?
5. Matching logic spec: what makes a lead match a property (price, area, beds, type)? Expected latency?
6. Which languages per market (e.g. UAE en+ar? Wiyana ar only or ar+en? ES es+en? IT it+en?).
7. Bug tracker to file into (Jira/Linear) and severity definitions.
8. Data rules: can we create/delete records on staging freely? PII constraints.
