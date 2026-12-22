# DPA Lead Rules — what counts as a real lead under the Fullmer method

Rebuilt 2026-12-22 from the owner's own DPA materials (book, toolkit guides,
October 2026 bootcamp transcripts and chats, podcast transcripts). Purpose: tell
anyone building ingest or scoring what the method itself would accept, down-rank
or reject, so the board stops loading rows the method would throw away.

This file is about **lead qualification**. Triage checkpoints, the SET+PRU
review, call facts and lane routing are already mapped to code in
[DPA_OPERATING_PLAYBOOK.md](DPA_OPERATING_PLAYBOOK.md) and are not repeated here.

**Reading rules.** Everything is paraphrased. "Not stated" means the material
gives no number. *(inference)* marks my reading, not the material's words.
The material is Texas-centred; anything that depends on state law is tagged
**[confirm NC/SC]** and collected in Part 6. Nothing here is legal advice.

## Source keys

| Key | What it is |
|---|---|
| BOOK ch.N p.X | *Distressed Property Secrets* (Fullmer, 2025). p.X is the book's printed page; the PDF sheet number differs (two printed pages per sheet). |
| TRIAGE cpN | *Curative Deal Triage Sheet* PDF, checkpoint N |
| DRF | *Deal Review Framework* (SET+PRU) docx |
| CALL | *Call Framework* docx |
| MON1 | `bootcamp_transcripts/October 2026 DPA Bootcamp - Monday Session 1_transcript.txt` (Fullmer) |
| MONQ | `vimeo_1239623240_transcript.txt` (deal-review Q&A, Fullmer) |
| TUE | `vimeo_1239983214_transcript.txt` (research session; presenter "Jordan", a Fullmer partner) |
| TUEQ | `vimeo_1239997565_transcript.txt` (Q&A, Jordan + Fullmer) |
| WEDQ | `vimeo_1240460606_transcript.txt` (Q&A) |
| THU | `vimeo_1240979112_transcript.txt` (six title defects; presenter "Ryan", a partner) |
| THUQ | `vimeo_1240999796_transcript.txt`; KYLEQ = `vimeo_1240982565_transcript.txt` |
| FRI | `vimeo_1241440281_transcript.txt`; FRIQ = `vimeo_1241494243_transcript.txt` |
| CHAT-MON | `dashboard_chat_exports/DPA Bootcamp October 2026 - Monday Session 2 Chat.docx` (DPA staff replies) |
| POD nnn | `podcast_transcripts/nnn_*.txt` (guests are not Fullmer; treated as secondary) |

`@1234s` is the transcript timestamp in seconds. Day labels on the `vimeo_*`
files are my inference from content; the filename is the reliable pointer.
Not every transcript was read end to end: the book and the three toolkit guides
were read in full; bootcamp and podcast transcripts were searched by topic and
read around the hits. The blueprint PNG is a program fact sheet with no rules.

---

## Part 1 — Why the business works

The operator buys **problems attached to real estate**, not houses: unpaid
taxes, dead owners with no probate, fractured heir ownership, lien stacks,
broken deed chains. Sellers are owners or heirs who know the problem exists and
cannot or will not fix it; they are paid a small amount to hand over their
interest and the operator takes their place (BOOK ch.9, ch.12; MON1 @2893s–2944s;
CALL §5). Profit is the gap between a deeply discounted purchase and resale of
the same property with marketable title, as it sits, with no renovation
(BOOK ch.7 p.31, ch.15).

- **Value basis is as-is, never ARV.** BOOK ch.7 p.31, ch.13 p.66, glossary;
  DRF "E" says use current fair market value.
- **Buy band:** 10 to 50 cents on the as-is dollar, aiming near 30; 70 is
  called uncommon (BOOK ch.7 p.31, ch.13 p.68, ch.18 p.101).
- **Resale band:** list at roughly 85 to 90 cents of retail, on the MLS, and cut
  the price if it has not gone under contract in about 30 days (BOOK ch.15
  pp.80–81, ch.23 p.125).
- **Typical deal:** 100-deal sample averaged about $48K all-in purchase against
  about $194K as-is value, forecast net about $125K; median cycle 90 to 120
  days (BOOK ch.7 p.32–34, ch.13 p.69, ch.18 p.100). A partner's 27-deal run
  averaged about $133K property value (TUE @950s–1054s).
- The operator is a "deal finder", not a deal creator: the lead must already
  contain a person who wants out (MON1 @2893s–2944s).

---

## Part 2 — Lead types the material names

Strength scale used below: **Primary** (the method sources from it),
**Supporting** (raises or explains a primary lead), **Weak alone**.

### 2.1 Property-tax delinquency — Primary source

- **The year rule.** Do not work owners in their first year of delinquency;
  filter to owners **two to three years behind**. First-year owners still
  believe they will catch up. Source: **BOOK ch.8 p.38** (printed page; PDF
  sheet 27), repeated at **BOOK ch.20 p.108** ("two to three years behind").
- **Distribution of closed deals by delinquency age** (partner's figures, TUE
  @1725s–1975s):
  - 1 to 2 years, arrears typically under $5K: about 20% of deals, low
    motivation.
  - 2 to 4 years, arrears roughly $4K–$15K: about 60% of deals. This is where
    title problems start to show through a plain delinquent list.
  - 5+ years, arrears $15K–$30K or more: about 20% of deals, and flagged as
    **caution**: often heir-occupied, and arrears can eat the equity.
- DPA staff JV-submission preference: over 3 years delinquent (CHAT-MON, staff reply,
  00:32:29). An NC operator guest says the same: wants
  owners consistently behind three or more years (POD 008).
- **Better than plain delinquency:** tax lawsuit filed, tax lien sold, or sale
  date set. Roughly one interesting file per 20–50 tax lawsuits versus one per
  few hundred plain delinquent rows (TUEQ @3464s–3659s). Recommended starting
  list for a beginner.
- **Other filters named:** older owner, long ownership, high dollar delinquent,
  out-of-state owner (BOOK ch.20 p.108).
- **Payment-history tells:** small irregular payments from people who are not
  the owner; payments made in a dead owner's name; arrears climbing with no
  payments versus someone actively paying down (TUE @2064s–2440s).
- **Disqualifies / stale:** paid current; living owner who occupies the
  property and has clear title (partner will "not touch", TUE @1757s–1784s,
  @3487s); arrears that consume the equity; property worth too little (see
  Part 3).
- **Read as:** delinquency is a symptom, the real problem is usually title
  (CALL §3; TUE @1834s). Fullmer still treats it as the single best list
  (BOOK ch.6 p.28, ch.8 pp.36–39).
- **Leads to:** direct owner/heir call, buy the interest subject to the taxes,
  pay taxes at resale closing or go on a payment plan (BOOK ch.14 p.75, ch.17
  p.94; FRIQ @686s–894s).

### 2.2 Deceased owner / heirship / no probate ("orphaned estate") — Primary

- **Qualifies:** owner of record is provably dead, no deed out of their name,
  and no formal or finished probate. Called the most common defect and where
  about 70% of deals live (BOOK glossary "Heirship"; BOOK ch.14 p.74; TUE
  @1144s–1179s; THU @3541s–3734s).
- **Best profile** (partner): no obituary, no probate, disconnected family,
  heirs living elsewhere, one or two heirs (TUEQ @3904s–3951s; FRIQ @1901s).
- **Down-ranks:** many heirs (double digits is a pass for the strict partner,
  a "make a few calls first" for another, KYLEQ @2613s–2715s); an heir living
  in the property; hostile occupant; estate debts above the real-estate value
  (TRIAGE cp2).
- **"Estate of" on the tax roll:** usable and good for beginners, but less
  preferred because it means someone is already telling the county or a probate
  exists (TUEQ @3904s–3951s).
- **Open probate with one personal representative** is scored CLEAN on the
  triage sheet (TRIAGE cp2), i.e. simpler, not better. *(inference: smaller
  discount.)*
- **Leads to:** build the family tree, buy each heir's undivided interest
  separately, cure by affidavit of heirship where the state allows, probate or
  heirship hearing where it does not **[confirm NC/SC]** (BOOK ch.14 p.74;
  MON1 @2997s–3052s; THU @3781s–3875s).

### 2.3 Fractured / multiple ownership and feuding co-owners — Primary

- **Qualifies:** undivided interests from death, deed or divorce where owners
  cannot or will not act together (TUE @1167s–1179s; THU @3636s).
- **Disqualifies:** TRIAGE cp1 HARD STOP reads "low equity **or** more than 15
  owners". Do not file partition against a co-owner who lives in the house
  unless they are the seller (THU @4167s).
- **Leads to:** one-by-one buyouts in silos; partition as leverage once a large
  share is held (see Part 5).

### 2.4 Foreclosure (tax and mortgage)

- **Tax foreclosure / tax suit / sale date:** Primary and time-boxed. Sellers
  often refuse, then call back days before the sale (MONQ @1044s). With weeks
  left the lien work may not be finishable (FRIQ @633s–790s).
- **Mortgage foreclosure:** Supporting. BOOK ch.2 cites a purchase two days
  before a foreclosure sale; one partner team says it does not pull mortgage
  foreclosure lists at all (POD 007); the NC guest works them and prefers
  **older loans** because age implies equity (POD 008). Equity threshold: not
  stated beyond the general bands.
- **Disqualifies:** no equity after payoff; sale already held and any
  redemption right gone **[confirm NC/SC]**.
- Buying at the auction itself is not the model (BOOK ch.14 p.77).

### 2.5 Liens and judgments — Supporting, also a price lever

- Named: IRS, child support / attorney general, judgment (credit card,
  personal loan), mechanic's, HOA, municipal code, old unreleased mortgages
  (BOOK ch.11 pp.54–57, glossary; THU @3924s).
- **Qualifies as opportunity:** total liens well under the spread (TRIAGE cp4);
  liens that are expired, mis-indexed, against a different person of the same
  name, or held by a defunct creditor (THU @3973s; FRIQ @740s).
- **Disqualifies:** liens above value; IRS liens stacked on an estate (TRIAGE
  cp4). "Governmental liens" is printed under both CAUTION and HARD STOP on the
  sheet; treat as caution-or-worse *(inference)*.
- **Not a lead source on its own in the material.** Strength alone: weak.

### 2.6 Code enforcement / demolition orders — Weak alone

- Fullmer says his team tried code-violation lists and the tax list beat them
  (BOOK ch.8 pp.37–38). The partner does **not** stack code-enforcement with
  tax data; code liens only explain a file already under study (TUEQ @3854s).
- Threshold: not stated. Cure: often settled around half, small mowing liens
  just paid (FRIQ @789s–843s).

### 2.7 Bankruptcy — Red flag, not a source

- Listed among tried-and-inferior lists (BOOK ch.8 p.38). Any past filing means
  check whether the property sits in the bankruptcy estate (BOOK ch.11 p.56).
  Active Chapter 7 or 13 without trustee approval is a HARD STOP (TRIAGE cp4).
  Recency window: not stated.

### 2.8 Divorce — Title event, not a source in Fullmer's own method

- One of three things that change a chain of title (deed, death, divorce); if
  both ex-spouses are still on title, pull the decree (TUE @2852s–2904s).
  A guest episode treats divorce as a sourcing category (POD 041). Thresholds:
  not stated.

### 2.9 Vacant / abandoned — Weak alone

- Vacancy matters as a **modifier**: vacant or absentee ranks up, occupied
  ranks down (POD 008; DRF "S" asks occupancy). Vacancy with no other facts is
  explicitly not enough to bring a deal in (TUEQ @1975s–2021s).
- A vacant house with taxes paid every year is still a lead only if a title
  story exists (example at MONQ @5896s). Threshold: not stated.

### 2.10 Landlocked / access — Supporting, niche

- Fullmer: somewhat under half of "landlocked" parcels have recorded access
  that is merely hard to find (POD 001). Staff: there is real risk of never
  getting an easement, so buy at 15–25% of perceived value (CHAT-MON, staff
  reply). TRIAGE cp5: no legal access plus low equity is a HARD STOP.

### 2.11 Title defects in the chain — Primary when value supports it

Six defects taught (THU @3541s–4264s): orphaned estates; unreleased liens and
judgments; missing owners; feuding owners; erroneous instruments; breaks in the
chain (unrecorded or late-recorded deeds). Contract-for-deed chains: the
presenter avoids them (THU @3684s). Forged deed or fraud is a HARD STOP
(TRIAGE cp6). A title mess on a roughly $30K property: do not pursue
(THU @4264s).

### 2.12 Missing owner — Supporting

Curable but slow (TRIAGE cp3). Search ladder then a business decision after
about four days of looking (THU @4069s). Multiple international owners plus low
equity is a HARD STOP (TRIAGE cp3).

### 2.13 Partition — A tool, not a lead type

See Part 5. A pending partition case as a lead source: not stated.

### 2.14 Excess (surplus) proceeds — Backstop, and a separate guest topic

Fullmer uses excess proceeds as a fallback: buy some heirs cheaply, and if the
rest cannot be solved, let the tax sale happen and claim the share of the
overage (WEDQ @3498s, @5892s; FRIQ @1437s; POD 008). Sellers rarely pursue
proceeds themselves (WEDQ @5136s). POD 012 is a guest episode on surplus-funds
recovery as its own business; thresholds, fees and claim deadlines were not
extracted here. **[confirm NC/SC]**

### 2.15 Others named

- **Squatters / non-owner occupants:** an operating cost, not a title defect;
  cash-for-keys preferred to eviction (MON1 @1774s).
- **Entities, churches, trusts:** workable; affidavits sometimes used in place
  of reinstating an entity (MON1 @3052s); a trust is only an ownership
  structure and the trustee is the counterparty (MONQ @6264s–6427s).
- **Owner in jail, hospital, or unaware they own it** (POD 008); "4 Ds" of
  death, divorce, disaster, detention (POD 041, guest).
- **Mineral rights:** POD 006 exists; not extracted.
- **Lists Fullmer says lost to the tax list:** pre-foreclosure, probate, water
  shutoffs, code violations, inherited lists, bankruptcy filings, driving for
  dollars, PPC (BOOK ch.6 p.28, ch.8 p.38).

---

## Part 3 — Numeric thresholds and time windows

| Rule | Value | Source |
|---|---|---|
| Tax delinquency to start calling | 2–3 years behind; skip year 1 | BOOK ch.8 p.38; ch.20 p.108 |
| Share of deals by delinquency age | 1–2 yr 20%; 2–4 yr 60%; 5+ yr 20% (caution) | TUE @1725s–1975s |
| Arrears typical per bucket | <$5K; $4K–15K; $15K–30K+ | TUE @1753s–1893s |
| Staff JV preference | under 3 heirs; over 3 yr delinquent; six-figure net spread | CHAT-MON 00:32:29 |
| Staff "250K rule" | worth $250K as-is, want in at about $100K or less | CHAT-MON 00:37:02 |
| Purchase price | 10–50% of as-is, target about 30% | BOOK ch.7 p.31; ch.13 p.68 |
| Sole owner offer ceiling | up to about 50% of as-is | THUQ @1857s |
| About four heirs | about 30% of value | THUQ @1857s |
| Infighting, one holdout | 15–20% of value | THUQ @1908s |
| Per-heir payout | "a few thousand" per person; $500–$3,000 common | CALL §5; WEDQ @3447s |
| Partner's average per owner | $6,900, about 11% of market value (purchase money only) | TUE @1001s |
| Same partner, elsewhere | $1,900 average per person (conflicts with row above) | WEDQ @3447s |
| Minimum spread (strict partner) | about $100K after taxes | TUE @2282s–2338s |
| Minimum equity per heir (strict partner) | about $50K per person | WEDQ @1973s; FRIQ @1901s |
| Conservative value shortcut | county assessed value x 60–80% | TUE @2294s–2314s |
| List floor by value | drop under about $80–90K; never work $15–20K parcels | TUEQ @1385s; TUE @3434s |
| Title mess on small parcel | about $30K property: no | THU @4264s |
| Post-cure spread | $50K+ CLEAN; under $50K HARD STOP | TRIAGE cp10 |
| Net under $100K | called risky by a partner | POD 007 |
| Owner count | more than 15 owners (or low equity) HARD STOP | TRIAGE cp1 |
| Strict partner's owner count | one or two owners | FRIQ @1901s |
| Chain of title | clean back 30+ years = CLEAN | TRIAGE cp6 |
| Cure timeline | <60 d CLEAN; 60–180 d CAUTION; >6 mo HARD STOP | TRIAGE cp8 |
| Cure cost | <$2.5K; $2.5K–25K; $25K+ | TRIAGE cp9 |
| Legal budget per deal | printed "$26-20K" (typo in source; read as roughly $20K) | BOOK ch.9 p.45 |
| Affidavit cure | 1–2 weeks | MON1 @3160s |
| Probate | 30–180 days in most places | MON1 @3160s |
| Partition / contested probate | 1–2 years | MON1 @3160s |
| Quiet title | 3–6 months cooperative; contested interstate probate 18 months | TRIAGE cp8 |
| Tax suit duration (Texas) | 4–6 months to 6+ years | POD 005 |
| Option period | 10–60 days plus 5–10 day close ("ninety days total" as printed) | BOOK ch.10 p.48 |
| Beginner contract runway | 30–45 days | BOOK ch.21 p.114 |
| Earnest money | about 1% of price | BOOK ch.10 p.49 |
| Missing-owner search | decide after about 4 days | THU @4069s |
| Partition share before filing | 50% to two-thirds; not 6% | THU @4119s–4167s |
| Landlocked buy price | 15–25% of perceived value | CHAT-MON 01:21:11 |
| Code-lien settlement | about half, 60 days to pay | FRIQ @843s |
| Resale list price | 85–90% of retail; 70–80% in a soft market | BOOK ch.23 p.125; MON1 @3375s |
| Price-cut trigger | not under contract in 30 days | BOOK ch.15 p.81 |
| Auction clearing price | about 80% in a hot market | THUQ @2001s |
| Leads per deal | about 30 on a filtered tax list; about 1 in 20 owners says yes | BOOK ch.20 p.108; ch.22 p.120 |
| Contact path | about half of contacts come through a relative or associate | bootcamp `vimeo_1240428930` @997s |
| Buying uninsured | about 95% bought without title insurance, closed by attorney | MON1 @3375s–3425s |
| Delinquency "how recent" for foreclosure, bankruptcy, divorce, code | not stated | — |

---

## Part 4 — Weak signals, name matching, skip tracing, identity

**Weak or not worth pursuing alone**

- One year of delinquency or small arrears (BOOK ch.8 p.38; TUEQ @3612s).
- Living owner with clear title, especially if they live there; the partner's
  test is "why would they sell for pennies?" (TUE @1763s, @3487s).
- Vacancy with nothing else (TUEQ @1975s–2021s).
- Code violations, pre-foreclosure, probate-mailer, bankruptcy, water-shutoff
  and inherited lists as stand-alone sources (BOOK ch.8 p.38).
- **List stacking is not the method.** Fullmer says his best deals did not come
  from "fancy list stacking" (BOOK ch.6 p.28); the partner pulls everything and
  reads each file rather than stacking pain points, and will not let AI filter
  beyond minimum value and de-duplication (TUEQ @986s, @1385s–1483s, @3854s).
  *(inference: a board score built from the count of stacked categories is not
  what the material describes; its test is one provable title or tax story
  plus enough equity.)*
- The biggest mess is not the goal: several compounding problems on one file
  is a reason to pass, not to rank up (FRI @2727s–2783s).

**Identity and matching**

- **Every file starts with a deed.** Prove who holds title from the land
  records before researching people; the assessor's owner name is only a
  starting contact (TUE @2030s–2055s, @2542s–2569s; TRIAGE cp1).
- **A skip-trace "deceased" flag is a prompt, not proof.** Confirm with a
  second source: docket (probate, inquest), land records, obituary, grave
  record, genealogy database (TUE @3380s–3434s, @4120s–4284s).
- **Match on more than the name.** Tie the person to the property address
  through address history, and match full date of birth; an age five years off
  was rejected in the worked example (TUE @4120s–4445s; POD 002; POD 063).
- **Common names:** a same-name stranger nearly became the seller in two
  told stories, caught only when the affidavit and title commitment were
  prepared (POD 022; POD 063). The county itself has sued the wrong same-name
  person (POD 001). Liens against a same-name different person are cleared by
  affidavit rather than paid (THU @3973s; FRIQ @740s).
- **Name changes:** search stalled for weeks until a married name surfaced
  (POD 008).
- **Obituaries are reference only**; they omit people, and families leave heirs
  off affidavits on purpose or by mistake, so verify (TUE @3119s–3171s; THU
  @3828s–3924s).
- **Seller statements are not evidence** of who owns or what is owed (BOOK
  ch.11 p.55).
- **Wrong number is not a dead end:** the number may belong to a relative;
  keep going (CALL §1; BOOK ch.20 p.109).
- Tools named: TLOxp (gold standard, access-restricted), Smart Skip, Skip
  Genie, IDI Core, IRBsearch, BeenVerified, ForeWarn, Ancestry, Find a Grave
  (BOOK ch.20 p.109; TUE; POD 008; chats). Private investigator or genealogist
  for the hard cases (BOOK ch.14 p.73, ch.20 p.111).

---

## Part 5 — Strategy by lead type

| Lead type | Who to contact, in order | Attorney needed? | Exit |
|---|---|---|---|
| Tax delinquent, living owner, clear title | Owner. Frame as taking over a problem. Offer up to about 50% of as-is (THUQ @1857s). | Deed prep only. | MLS as-is. |
| Tax delinquent, dead owner, no probate | 1) deed, 2) confirm death, 3) docket for probate, 4) family tree, 5) call heirs one at a time, never as a group (BOOK ch.14 p.74; TUE @3434s–3592s). | Yes for affidavit of heirship or probate; court work always needs a lawyer (MON1 @3104s). | Cure, title commitment before listing, MLS. |
| Tax suit / sale date set | Same, compressed. Sign lien settlements before paying anything; payment plan or contract to pull it from the sale where the tax office allows (FRIQ @686s–894s). | Often. | MLS, or let it sell and claim proceeds. |
| Many heirs, some refuse | Buy the willing first and cheaply; pay the last holdouts most (FRIQ @1488s). | Partition counsel if needed. | Partition by sale, or excess proceeds at tax sale. |
| Feuding co-owners | Buy a 50%–two-thirds share before filing; not against an occupant (THU @4119s–4167s). | Yes. | Partition usually forces a negotiated sale. |
| Lien stack | Check expiry, index, name, creditor status; settle, buy the debt, or partial release; never tell a creditor a sale is pending (THU @3973s–4069s). | Sometimes. | Seller price drops as lien work rises. |
| Missing owner | Free search ladder, then investigator; about 4 days (THU @4069s). | Yes if quiet title or publication. | — |
| Broken chain / bad instrument | Find and record the missing document; correction affidavit; quiet title if all parties are dead (THU @4216s–4264s). | Yes for quiet title. | — |
| Landlocked | Trace the parent tract for recorded access; approach neighbours (POD 001; CHAT-MON). | Maybe a suit. | Sell with access, or to the neighbour. |
| Mortgage foreclosure | Owner or heirs before sale; call relatives and neighbours, not just the borrower (POD 008). | Deed prep. | MLS. |

Common mechanics, all lead types:

- First call is discovery only; no firm price (CALL; see playbook Part 3).
- Contract with an option period before committing (BOOK ch.10 pp.47–48).
- Do your own title run first; a third-party title report is about $200
  (BOOK ch.11 p.53; MON1 @3479s).
- Buy subject to taxes and liens; settle them from resale proceeds where
  possible (BOOK ch.14 p.75; TUE @1054s).
- Sell through a title company so the cure is independently checked
  (MON1 @3537s–3588s).
- Walk when framing fails or the numbers do not hold (FRI @2834s; BOOK ch.13
  p.70).

---

## Part 6 — NC/SC caveats (confirm with counsel before encoding)

Every item below is stated in the material for Texas or another state, or by a
podcast guest, and must be confirmed for NC and SC before any rule depends on
it. The agency's NC+SC attorney is the right check.

1. **Tax enforcement mechanics.** The 2–3 year rule rests on Texas practice
   where the county sues after years of arrears and timing varies widely by
   county (BOOK ch.8 p.38; TUE @1898s; POD 005). How long NC and SC take from
   delinquency to sale: not stated in the material. The partner says the year
   ranges are state-specific (TUE @1795s).
2. **Tax-deed versus tax-lien state.** The material says to learn which you are
   in, and that in a lien state the owner still holds title after the lien is
   sold and can still sell (TUE @1655s–1679s; TUEQ @5927s–5975s). A guest says
   SC is a tax-lien state and that his NC-based team stays out of SC (POD 008).
   Guest claim only.
3. **Redemption after sale.** Texas redemption terms are quoted (six months and
   a 25% premium mentioned at TUEQ @4808s; the passage is garbled). BOOK
   glossary says redemption varies by state. NC upset-bid and SC redemption
   periods: not stated.
4. **Affidavit of heirship as a cure.** Taught as the standard fix, with the
   caveat that some states (Florida named) require court administration (THU
   @3781s–3828s). A guest says that in NC no probate is needed once the owner
   has been dead over two years and that he waited for that mark (POD 008).
   Guest claim only.
5. **Intestate succession.** Who inherits differs by state (TUE @3010s).
6. **Homestead, spousal and community-property rights.** Texas is a
   community-property state; spousal joinder and homestead lien protection are
   discussed in that frame (FRIQ @3246s; THU @4021s; TRIAGE cp7).
7. **Judgment and lien expiry.** "Past the statute of limitations" is used
   without a period (FRIQ @740s). Period: not stated.
8. **Partition.** Guest says NC has not adopted the Uniform Partition of Heirs
   Property Act (POD 008). Guest claim only.
9. **Excess proceeds.** Who may claim, how, and deadlines vary (WEDQ @5136s).
10. **Adverse possession.** A five-year taxes-paid figure is quoted for one
    state (MONQ @5311s). Do not carry over.
11. **Closing without a title company.** Described as the norm for the
    purchase side, by attorney-prepared deed (MON1 @3375s–3425s). NC and SC
    attorney-closing rules: not stated.
12. **Foreclosure type** (judicial or power of sale) varies by state (BOOK
    glossary).
13. **Tax due dates and when a bill becomes delinquent:** not stated for any
    state. A board rule that counts "years delinquent" needs the NC and SC
    calendar *(inference)*.
14. **Seller disclosure** duties at resale vary (BOOK ch.23 p.126).

---

## Part 7 — Board implications

Each check cites the rule it comes from. These are proposals for ingest and
scoring, not descriptions of current code.

1. **Do not treat one delinquent tax year as a qualifying signal.** Require two
   or more completed delinquent years for a tax-only lead; score 2–4 years
   highest; flag 5+ years for an equity and occupancy check rather than ranking
   it up. (2.1; BOOK ch.8 p.38; TUE @1725s–1975s.)
2. **Store delinquent years and arrears separately** and compare arrears with
   value; arrears that consume the equity disqualify. (2.1; TRIAGE cp4.)
3. **Rank a filed tax suit, sold tax lien or set sale date above plain
   delinquency.** (2.1; TUEQ @3612s.)
4. **Value on an as-is basis only.** No ARV in the qualifying equity figure;
   where only an assessed value exists, haircut it (60–80%). (Part 1; TUE
   @2294s.) This is the gap the playbook already notes for `equity_band`.
5. **Apply a value floor.** Under roughly $80–90K as-is is out for the strict
   buy box, and a title problem on a roughly $30K parcel is a pass. Make the
   floor a setting. (Part 3.)
6. **Require a spread test.** Minimum $50K post-cure (TRIAGE cp10); offer a
   stricter $100K setting (TUE @2282s; CHAT-MON).
7. **Compute equity per heir** where an heir count exists; under about $50K
   per person down-ranks. (WEDQ @1973s.)
8. **Owner/heir count:** more than 15 is a hard stop; one to three is the
   preferred band. (TRIAGE cp1; FRIQ @1901s; CHAT-MON.)
9. **A living, occupying owner with clear title is not a curative lead.** Do
   not let tax delinquency alone promote it. (TUE @1763s, @3487s.)
10. **Death needs two independent sources tied to the deed-holder**, with date
    of birth or address linkage, before a row is labelled deceased-owner. A
    skip-trace flag or name match alone is insufficient. (Part 4.)
11. **Deceased-owner leads need "no deed out" and probate status.** A deed
    recorded out of the decedent, or a closed probate with distribution, means
    the lead type is wrong. (2.2; TUE @2653s–2696s.)
12. **Liens, code violations, bankruptcy, divorce and vacancy must not qualify
    a row on their own.** Attach them as modifiers to a tax or title lead.
    (2.5–2.9; BOOK ch.8 p.38; TUEQ @3854s.)
13. **Do not score by number of stacked categories.** *(inference from Part 4;
    the material's own test is one provable story plus equity.)*
14. **Same-name lien and judgment hits are unverified until matched** on more
    than name; show them as "possible", never as confirmed exposure. (Part 4.)
15. **Occupancy is a ranking field.** Vacant or absentee up; heir-occupied
    down; hostile occupant is a stop. (2.2; 2.9; TRIAGE cp2.)
16. **Active bankruptcy is a stop flag, not a lead.** (2.7.)
17. **Age out stale rows.** Taxes paid current, sale completed, or deed
    transferred should drop the qualifying status. The material gives no
    freshness windows; pick them with NC/SC counsel. (2.1; 2.4; Part 6.)
18. **Tag every state-law-dependent rule** with its state and source so NC and
    SC values can replace Texas ones. (Part 6.)

---

## Owner decisions, 2026-12-22 (what the code now encodes)

These are the owner's choices, made after reading this document. They are not statements of
NC or SC law. Where a number depends on how either state enforces a tax debt, the legal
timeline is **unconfirmed with counsel** (Part 6 items 1 and 13) and the number may change.

1. **Tax lead = 2 or more completed delinquent years** ("Let's stick to 2+ years overdue").
   A levy year counts once its bill is past the state's late date (NC January 6, SC January 16
   of the following year). The threshold is the owner's decision; the NC/SC legal timeline is
   unconfirmed. One completed year is a watch-list row (`tax_one_year_late`), a bill not yet
   late is `tax_bill_not_due`; neither scores. A row whose year count cannot be determined
   keeps its state. 2 to 4 years is the best band; 5 or more still qualifies, earns nothing
   extra, and shows the caution "check equity and occupancy" with the arrears set against the
   as-is value where both exist. Code: `tax_calendar.TAX_LEAD_MIN_COMPLETED_YEARS`,
   `distress_score.tax_years_standing`, `tax_ingest_guard.label_for`, `call_ready.tax_fact`,
   `scripts/tax_label_sync.py`. The one-year part is switched on per source list
   (`distress_score.YEAR_ENUMERATING_SOURCES`, `TAX_ONE_YEAR_RULE`): it applies only to sources
   confirmed to list every unpaid year.
2. **Prison or jail match: the county must agree.** A name match scores only when the record's
   county (county of conviction for NC DAC, offense county for SC DOC, booking county for a
   jail) is the property's county or the county of the owner's mailing address. A stored match
   with no county is held. A jail booking whose middle name agrees with the owner's still
   counts. Federal records carry no county and stay held. Age, birth year and middle name are
   stored and not used for scoring. Code: `signal_freshness.incarceration_held_reason`.
3. **Divorce counts only when filed after the owner acquired the property, within 5 years**,
   and it is a modifier: it never qualifies a parcel with no tax or title story. A row with no
   acquisition date is held, not guessed. Code: `distress_score._divorce_signal`,
   `distress_score.acquisition_date`, `_STORY_SIGNALS`.

## Where this differs from, or adds to, the companion playbook

- **Checkpoint 1 hard stop.** The triage sheet prints "Low equity **or** more
  than 15 owners". The playbook renders it as low equity plus more than 15.
- **Checkpoint 4.** The sheet lists "Governmental liens" under both CAUTION and
  HARD STOP; the playbook omits this.
- **Lane A (living owner, delinquent tax, clean title, self-close)** is the
  profile the partner says he will not touch and the bucket producing the
  fewest deals. Fullmer's book still calls the whole tax list. The material
  itself is split; the playbook presents Lane A without that caveat.
- **Lane D "bid at auction"** is outside the model as written (BOOK ch.14
  p.77); the method buys from the owner before the sale.
- **Spread floor.** The playbook cites the sheet's $50K. Partners and staff use
  about $100K and about $50K per heir.
- **Distress stacking** as a scoring basis has no support in the material
  (Part 4).
