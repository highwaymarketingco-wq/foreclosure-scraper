# DPA Lead Rules

The rule book for the lead board (146 counties in North and South Carolina). Check it before judging any source, signal, row or score.

Rewritten 2026-12-22. It replaces the earlier version of this file in full. Section 9 lists what changed and why.

**Research reference, not legal advice.** Nothing here tells anyone what the law allows them to do with an owner, an heir, a creditor or a court. Legal values come from `docs/law/NC_LAW_REFERENCE.md` and `docs/law/SC_LAW_REFERENCE.md`, which are themselves research notes with a list of things they could not confirm. A real transaction needs a North Carolina or South Carolina attorney.

---

## 0. How to use this file

### 0.1 What it is built from

| Source | What it gave |
|---|---|
| The "DPA" course by Logan Fullmer (the founder): the book, the toolkit guides (call framework, triage sheet, deal review handout), the bootcamp video transcripts and chats, and 70 podcast episodes. 95 source files, every one read end to end | How the course picks, checks and ranks leads |
| Four merged spec documents written from that read (foreclosure lens; DPA lens; scoring, state statements, warnings and disagreements; one property start to finish) | The rules, settings, fields and warnings below |
| `docs/law/NC_LAW_REFERENCE.md`, `docs/law/SC_LAW_REFERENCE.md` | Every North Carolina and South Carolina legal value in this file, each with its statute |
| The owner's decisions of 2026-12-22 | Section 1 |

The course is Texas-centred. It cites no North Carolina or South Carolina statute, form or county procedure anywhere. South Carolina is not mentioned in the book, the guides or the bootcamp chats at all.

### 0.2 Who is speaking

Numbers in this file are tied to whoever gave them. No names of staff, attendees or guests are used.

| Label | Meaning | Weight |
|---|---|---|
| founder | The course author, speaking for himself in any medium | First |
| book | The founder's book | First (the transcripts are fuller where they differ) |
| triage sheet | The founder's ten-checkpoint scoring sheet | First, with its printed defects (section 9) |
| partner A | The research partner (reads lists line by line; tight buy box) | Second |
| partner B | The offers and title-defects partner | Second |
| partner C | The probate partner | Second |
| a fourth partner | Named only where his box differs | Second |
| staff adviser | Coaches, advisers, office callers, listing staff, unsigned program handouts | Third |
| guest operator | Podcast guests, graduates, vendors, outside operators (one of them works North Carolina) | Fourth; a vendor's figures about its own product are unaudited claims |

Weight follows the speaker, not the medium. The founder on a podcast outranks a staff adviser in the bootcamp.

### 0.3 Reading rules

1. **Decided** means the owner has decided it. Do not reopen it.
2. **Proposal** means the spec writers or this file suggest it and no speaker or statute supplies it. It waits for the owner.
3. **Pending owner decision** means a named question the owner has been asked and has not answered.
4. A number with no speaker and no statute beside it should not be in this file. If you find one, treat it as an error.
5. Where speakers disagree, the board holds a named setting with the stricter and looser value and whose each is. It never averages them.
6. No Texas legal period, share, fee cap or lien rule may drive a North Carolina or South Carolina row.
7. If something is not covered here, look in the specs. If the specs do not support it, it is not a rule.

### 0.4 Permanently excluded sources

HUD, South Carolina voter data and North Carolina judicial-sale law are excluded by the owner. They are not gaps and are not listed as remaining work anywhere in this file.

---

## 1. Owner decisions

### 1.0 Decided later on 2026-12-22. These override anything below marked "pending" or "proposal".

1. **South Carolina tax leads use stages, not years.** Not due (before 16 Jan) / penalty (16 Jan to 16 Mar) / in execution (17 Mar to the county's sale date) / sold, in redemption (sale date + 12 months) / held by the Forfeited Land Commission. The 2+ completed years rule applies to North Carolina only and is unchanged there. Section 1.3 is therefore decided, not pending.
2. **Foreclosure is its own lane and is not "distress".** A row at or headed to a mortgage foreclosure sale or a tax sale (suit filed, order of sale, sale dated, sold, redemption, surplus) belongs to the foreclosure lane. Distressed property (the DPA lane) is upstream of any sale: unpaid tax without a sale, dead owner, heirs, title defects, dissolved entities. Two separate scores, never blended; a parcel may appear in both lanes; a score only shortlists and a person grades the lead. Section 6.4 is therefore decided.
3. **Prison and jail records are not a scoring signal in either lane.** They are kept only as a way to locate a person (owner or heir), and only with a matching county (state rosters). Federal custody matches have no county and are never shown as more than "name only".

4. **Pre-foreclosure label.** A foreclosure or tax suit filed with no sale date yet is in the foreclosure lane, labelled `pre-foreclosure` and shown plainly as "headed to foreclosure". A property with a distress story as well appears in both lanes and carries that label in both.
5. **Bank-owned (REO) listings stay on the board**, labelled `bank_owned`, as their own category. They are not distress leads and not foreclosure-lane sales; they get neither score.
6. **Ordinary for-sale listings found by a keyword** (owner undecided): kept on the board, labelled `listed_for_sale`, unscored, out of the lead views until he decides. The asking price is a `list_price`, never an opening bid or a payoff.
7. **Value floor and spread are sorting labels only** (start at $80,000 as-is value and $50,000 spread; both settings). Rows below them are tagged and sorted lower, never hidden or removed.
8. **Registry rows (dams, fuel tanks)** are not leads when the row is only a registry entry. Condition from the owner: this applies only where the entry is verified to be a real dam or commercial tank site. A registry entry that is actually a house (for example a home heating-oil tank) is a property like any other and keeps the fact as a caution.

### 1.1 Decided on 2026-12-22. Do not reopen.

**(a) The year rule for plain tax delinquency.**
- A lead whose only reason is a plain unpaid tax balance needs **2 or more completed delinquent years**.
- **2 to 4 years scores highest.**
- **5 or more years** carries the caution label **"check equity and occupancy"**. The label never lowers rank.
- A current-year bill, or one late instalment, is never a lead.
- In code: `tax_calendar.TAX_LEAD_MIN_COMPLETED_YEARS`, `distress_score.tax_years_standing`, `tax_ingest_guard.label_for`, `call_ready.tax_fact`, `scripts/tax_label_sync.py`, `distress_score.YEAR_ENUMERATING_SOURCES`, `TAX_ONE_YEAR_RULE`.

**(b) Prison or jail matches.**
- A custody match needs a **second matching field, and that field is county**. A name alone is never a match.
- The county compared is the county of conviction (North Carolina prison records), the offence county (South Carolina prison records) or the booking county (jail rosters).
- A record with no county is held back. Federal custody records, which carry no county, are held back.
- A custody match is a fact about where a person is. It is never a score by itself.
- In code: `signal_freshness.incarceration_held_reason`.

**(c) Divorce.**
- A divorce counts only if it was **filed after the owner bought** the property and **within the last 5 years**.
- It is shown as a research prompt (is the former spouse still on title; pull the decree), not as distress. A divorce with clean title and no other signal is not a lead.
- In code: `distress_score._divorce_signal`, `distress_score.acquisition_date`, `_STORY_SIGNALS`.

### 1.2 SCOPE GUARD for the year rule

**The year rule gates only rows whose sole reason is a plain tax balance.** It never suppresses a row, and never lowers its rank, when the row has any of these:

| The row has | Why the year rule does not apply |
|---|---|
| A proven or likely dead owner | The title fact is the lead; the tax balance is only how the row was found |
| "Estate of", "heirs of" or similar naming on the roll or in a suit | Someone has already told the county the owner died |
| A break in the chain of title (section 2B) | Same |
| A dissolved entity as owner | Same |
| **Any foreclosure stage**: suit filed, order of sale, sale dated, sold and in redemption (or in the upset-bid period) | The clock is the lead; years of arrears are irrelevant to it |

Tests that must pass:
- A parcel one year delinquent with a verified dead owner and no probate appears in the DPA lens.
- A parcel one year delinquent with a filed tax foreclosure appears in the foreclosure lens.
- A six-year tax-only lead ranks exactly where it would without the label.
- The gate result does not change when only the dollar balance changes.

Support in the material: the founder says taxes have little to do with it and has bought houses with under $1,000 owed; partner A says about a fifth of his deals were one to two years behind; a graduate's largest deal was one year delinquent with a suit filed.

### 1.3 PENDING OWNER DECISION: South Carolina and the year rule. Not yet decided.

South Carolina cannot use the year rule as written. Under South Carolina law one unpaid year goes to a county tax sale within about a year, followed by a 12-month redemption period (S.C. Code § 12-45-180, § 12-51-40, § 12-51-90). A parcel rarely gets the chance to build up two completed delinquent years; when it shows several, that is a data question (voided sale, uncollectable list, Forfeited Land Commission) before it is extra distress.

**The proposal** (from the South Carolina law file; awaiting the owner):

| Proposed SC stage | From | To | Lead meaning |
|---|---|---|---|
| Not due | Bill issued | 15 January | Never a lead |
| Penalty | 16 January | 16 March | Not yet delinquent for enforcement; never a lead by itself |
| In execution | 17 March | County sale date | Owner is being noticed; parcel will be advertised |
| Sold, in redemption | Sale date | Sale date + 12 months | Strongest stage: the owner still holds title and can still sell |
| Held by the Forfeited Land Commission | No outside bidder at sale | Up to 5 years after redemption ends | Former owner may still sell with the Commission's approval (§ 12-59-50) |

Under the proposal the year rule would apply to North Carolina rows only.

**Until the owner decides: the year rule is not applied to South Carolina rows.** South Carolina tax rows are held with their dates and shown as "SC tax stage rule pending".

---

## 2. Two lenses

The board reads every parcel through two separate lenses. **They are never blended into one score.** A parcel may sit in both, with one score in each.

| | FORECLOSURE lens | DPA (curative title) lens |
|---|---|---|
| The question | Is a creditor's clock running, and how long is left? | Is the title broken, so that it cannot be sold in the ordinary way? |
| What makes a lead | A stage and a date | A break in the chain of title, or debts and ownership problems that block a sale |
| Ranked on | Days to sale and equity | Title fact, then equity, then workability, then time since death |
| Goes stale when | The date passes, the debt is paid, or the sale closes | The title is cured, a probate is moving, or another buyer is on file |
| Owner alive? | Often. A living owner with clean title and a sale date belongs here | Usually not, but death is not a gate |

The strongest row on the board is a parcel in both lenses: a dead owner with a foreclosure date. The founder cites a study of three large Texas cities in which about half of tax-sale property was inherited; that is a Texas figure and is not a North Carolina or South Carolina rate.

### 2A. FORECLOSURE lens

**A foreclosure lead is a stage plus a date.** Hold one stage field and never collapse two stages into one (a judgment is not a sale).

**General rules, both states**

1. The course's money is made by reaching the owner **before** the sale (founder, partners, staff adviser). The board is built for pre-sale contact.
2. Stage is a filter and a sort key, never a hard gate. Speakers disagree on which stage to start with: partner A works filed suits and dated sales first; partner C and the founder tell beginners to start on the plain delinquent list, which has fewer deadlines.
3. Re-check the stage after any contract and at every stage change. A row cannot show "sale date set" without a date it was last re-checked.
4. People named as defendants by the plaintiff are a contact list. They are not verified owners or heirs (section 3).
5. Never infer "no mortgage" from tax delinquency (section 3).
6. A living owner with clean title and a sale date is a real foreclosure lead for the founder, partner B and staff advisers. Partner A works one only where the owner does not live there and an order of sale or default judgment exists. It is never scored with DPA signals. See setting 6 in section 4.
7. The founder's litigation rule: a pending lawsuit is a reason to stay away **unless** it is a tax suit, a tax foreclosure or a mortgage foreclosure.
8. A passed sale date does not make the row dead. Check whether the sale was pulled or postponed, whether an upset-bid or redemption period is open, and whether surplus exists.
9. A row on an exemption, deferral or payment plan is labelled, not silently removed.
10. Do not screen a foreclosure row out on a low balance alone, or on taxes that exceed the assessed value alone (founder; staff adviser).

**Lead types**

| Type | Qualifies when | Goes stale when | Timing fields |
|---|---|---|---|
| F1. Mortgage foreclosure, before sale | A foreclosure is filed or a sale is noticed, and equity survives taxes, the mortgage and known liens. Stronger with a dead owner of record and nothing in probate, or an old loan (guest operator). A staff adviser's test: net equity above $100K is worth a look. A guest operator's test: the amount claimed is below the assessed value | Equity is thin; the debt is reinstated or paid; the sale has closed. A guest operator says about two weeks before a sale is too short to work a new file | Stage; filing date; notice of hearing date (NC); sale date; days to sale; loan date and original amount; lender; borrower's date of death; whether a deficiency is sought (SC) |
| F2. Tax foreclosure started | NC: the lien is advertised, a foreclosure suit is filed, or an in rem judgment is docketed. Partner A's hit rate on filed suits: one or two deals in the first 20 to 50, against one in a few hundred plain delinquents (Texas experience) | Taxes paid; a payment plan or tax loan taken; the owner occupies and is contesting (leave alone, guest operator) | Stage; advertisement date; docket or filing date; case number; plaintiff firm for each taxing unit; service date and method for each party; "unknown heirs" named; judgment date; suit age |
| F3. Tax sale ordered or dated | A sale date exists. Includes long-dissolved entities headed to sale | Days too few to act; a living sole owner pays (a good outcome, not a failure); half the parcel already sold | Order date; sale date; days to sale; sale type; minimum bid; postponed or pulled count; occupancy; share of ownership already held, shown beside days to sale |
| F4. Sold, clock still open | NC: sale held and the 10-day upset-bid period is open. SC: sold at tax sale and inside the 12-month redemption period (pending decision 1.3) | NC: the upset period ends with no new bid. SC: redemption ends and the tax title issues | Sale date; sale price; buyer; last upset bid date (NC); redemption deadline and cost (SC); deed recorded |
| F5. Surplus after a sale | A sale brought more than the debt. The money belongs to whoever the statute names (section 5), after junior liens | Claimed, paid out, or passed to the State Treasurer or county | Sale date; debt; sale price; computed surplus; who holds it; claim filed; deadline |

F5 is shown as a fact for the owner's own benefit and as a reason to make contact. It is never a fee workflow (section 8). The founder's team does not raise excess proceeds with sellers; a guest operator says full disclosure is the only pitch that works. The board therefore holds "estimated excess if sold" as an internal estimate, never as seller-facing text.

**North Carolina clocks** (all from the NC law file; full citations in section 5)

| Clock | Value |
|---|---|
| Tax lien attaches | 1 January of the tax year |
| Tax due | 1 September. A bill unpaid from 1 September to 5 January is not late |
| Tax delinquent | **6 January** of the next year |
| Lien advertised | Between 1 March and 30 June |
| Route | The county forecloses its own lien: by lawsuit (mortgage-style) or by docketed judgment and sheriff's sale (**in rem**). Neither tax-deed nor tax-lien |
| In rem path | Notice at least 30 days before docketing; execution no sooner than 3 months and no later than 2 years after indexing; sheriff's sale on 30 days' notice. Earliest sale about 5 to 6 months after the advertisement. That is a floor, not a forecast |
| Mortgage-style path | No fixed clock |
| After the sale | **10-day upset-bid period, restarting with every upset bid.** Upset bid at least 5% higher, minimum $750 |
| Redemption after the sale closes | **None** |
| Mortgage foreclosure | Power of sale with a hearing before the clerk: 45-day pre-notice on home loans; 10 days' notice of hearing (20 if posted); sale posted 20 days; 10-day upset period, restarting; the owner may pay off until the upset period ends; no redemption after |

Upset bids never appear anywhere in the course. Any course statement about timing after a sale is Texas and must not be shown on a North Carolina row.

**South Carolina clocks** (all from the SC law file; full citations in section 5)

| Clock | Value |
|---|---|
| Tax due | By **15 January** after the tax year |
| Penalties | 3% on **16 January**, a further 7% on **2 February**, a further 5% on **17 March** (15% in all), when the execution issues |
| Route | The county delinquent tax collector sells the property itself. No lawsuit, no lien certificates, so there is no court case to find |
| Notice | Notice from 1 April; certified notice after 30 days; three weekly advertisements |
| Sale | Usually the county's **autumn sale** (October to December; from county pages, not statute). Store each county's actual date |
| Redemption | **12 months** from the sale. Cost: taxes, penalties and costs plus 3%, 6%, 9% or 12% of the bid, by quarter |
| Mortgage foreclosure | **Judicial only**, referred to the master in equity; sale advertised 3 weeks; sale on the **first Monday** of the month; **bidding stays open 30 days only if a deficiency is sought**; no redemption after the sale found |
| Lis pendens | Void unless service or publication follows within 60 days; lasts **5 years**; may be refiled |

### 2B. DPA (curative title) lens

The model: buy property that cannot be sold through a title company, and that the owners will not or cannot fix, at a deep discount to its as-is value; cure the title; resell as-is. The founder describes his people as finders of deals, not makers of them. He says ownership disputes are about 70% of the business and the book says heirship is about 70% of deals. About two thirds of his deals are, by his account, not complicated.

**A list row is not a lead.** A row is a prospect. It becomes a lead only when a person has read the file and graded it (section 6).

**The break-in-chain test** (partner A's method). "Died in title" may be shown only when all three fields below are present with their evidence, and the probate search is logged.

| # | Field | Evidence the board must hold |
|---|---|---|
| 1 | **Vesting deed** | The instrument by which the owner of record took title: reference, date, grantee as written |
| 2 | **Proof of death** | Death shown by independent sources, matched to the owner on **date of birth or address**, never on name alone. Standard: two or more independent sources, or one vital or court record |
| 3 | **No deed out** | A search of the land records showing no deed, distribution deed or other transfer out of that owner or the estate. Result stored as "none found" with the date searched, or "found" with the instrument |
| + | **Probate search logged** | For every dead person in the chain: names searched, counties searched (county of death, county of the property, each county lived in), method, date, result including "none found". A file with an unchecked decedent cannot be marked ready (partner C's checkpoint rule) |

Tests: a row with a death but no deed-out search shows "chain not checked", not "died in title". "No probate" can be shown only when a log entry exists for the county of death and the county of the property.

Related rules:
- Three things change a chain: a deed, a death, a divorce.
- An instrument recorded after the signer's date of death is a fraud flag, and also a lead.
- Do not forget the first spouse to die.
- If a probate exists, stop and read the file. Buying heirs out without reading it has bought nothing (partner C).
- A family tree is not title.
- The triage sheet rates a break in the chain, and a dead owner with no probate, as CAUTION. The best DPA leads therefore never score all-clean on the sheet. Do not let a clean triage tally raise lead rank.

**Lead types**

| Type | Qualifies when | Strength | Notes |
|---|---|---|---|
| D1. Orphaned estate (died in title) | The break-in-chain test is met: owner dead, no will or probate, or a will never probated, or a probate stalled or abandoned | Strongest single type | "Orphaned estate" is the course's term, not a legal one. Partner A: about 80% of files bought had no probate ever started. The founder: about half his decedents had no obituary, and often there is no marker at all |
| D2. Estate naming on the roll | The owner line reads "estate of", "heirs of", "et al", "et ux" or similar | Strong positive | It proves a death was reported, not that the chain is broken; run the test. Never filter these rows out. Carry an "expect competition" label. Partner B acts on it; partner A prefers deaths with no marker but keeps these |
| D3. Heirs and fractured ownership | Several owners or heirs **and** a second problem (death, unpaid tax, liens, conflict) | Strong with the second problem; nothing without it | Several owners alone is not a lead (partner C). Each heir decides separately. Counts jump after research |
| D4. Plain tax delinquency | Decision 1.1(a) and the scope guard | Qualifies alone at 2+ completed years (NC). Weakest row when it is a living owner who is merely late | Must be currently delinquent real property: not "ever delinquent", not business or personal property tax. Re-check "still unpaid; if paid, by whom" before the row is callable |
| D5. Living owner blocked by debts | A living owner cannot sell because tax, federal, child-support or judgment debt blocks it; or the owner is absent, in custody, in care, or has forgotten the parcel | Real but a minority | The founder says do not drop these and do not narrow to death only. Partner A usually passes on a living owner of record. See setting 5 in section 4 |
| D6. Dissolved or dead entity | The owner is an entity long dissolved, with years unpaid and a traceable or dead principal | Real lead; about 2 in 100 of partner B's purchases | A fourth partner treats defunct companies as their own lead type. Prefer entities untouched for decades over ones with recent filings (partner B). An entity that took title recently is another investor's inventory, not a lead (staff adviser) |
| D7. Liens and judgments | Debts against the owner, a prior owner or an heir block a sale | Workable; the founder puts it at perhaps 5 to 10% of his deals. Mainly a price lever and a second problem | **Dollars, not count.** A lien larger than the value is not automatically a stop. Search prior owners and every heir, not only the owner of record |
| D8. Chain defects | An unrecorded or late-recorded deed, wrong legal description, missing spouse's signature, a divorce decree that ordered a deed never recorded, a forged or post-death instrument | Strong when the defect has already killed a sale | Forged deed is a HARD STOP on the triage sheet. The founder: quiet title is not a tool for heirship |
| D9. Vacant land with a recorded title or access defect | Land whose title or access problem is of record | Its own lead type | Property type is never a distress signal by itself. "Vacant" alone adds nothing. A guest operator in North Carolina says about 70% of his business is tax-delinquent land |

**Supporting signals** (never a lead alone; shown as separate facts)

| Signal | Rule |
|---|---|
| Code enforcement, demolition, mowing liens | A stacking fact on delinquency or death. A visible field and an optional filter, never a required one. Speakers disagree (section 6) |
| Bankruptcy | Active: caution until the trustee's position is known (active Chapter 7 or 13 without trustee approval is a HARD STOP on the triage sheet). Past: a title item to price. Compare an heir's filing date with the inheritance date |
| Divorce | Decision 1.1(c) |
| Vacancy | The best multiplier on every other type, because it removes the occupant problem. Unverified until checked |
| Custody | Decision 1.1(b). A locate fact |
| Missing owner | A cost and time line, not a signal |
| Payments stopped at or near the owner's death | Partner A's strongest tell |
| Taxes paid by a name that is not the owner or a known heir | A clue (squatter, adverse-possession hint, relative with receipts). A payer is a clue, not a claimant |
| Other parcels in the same owner's, decedent's or family's name | One call, several files |

**What disqualifies or holds a row in the DPA lens**

| Condition | Treatment |
|---|---|
| A recent probate that is moving under one representative | Rank down; an ordinary purchase, not a curative lead (partner A moves on) |
| Death within weeks | Do not surface for contact. A staff-level rule in the material: do not call a family days after a death |
| Current owner is an entity that took title recently | Not a lead, unless that entity is itself dissolved or its principal is dead. The window is setting 17 (a proposal) |
| A recorded memorandum of contract or competing recorded interest | Flag "another buyer on file" |
| Account on an exemption, deferral or active payment plan; recent payer; occupant contesting | Label and leave alone |
| A sole living owner with clean title who simply wants to sell or simply pays | Not a lead |
| Value below the lowest floor | Exclude (the founder's test: would you take it for free with all its problems) |
| Estate debts above the value of the real estate | HARD STOP on the triage sheet |
| An interest holder lives there and will not sell | Strong caution; see setting 15. The founder will not work an owner-occupant who holds a share and wants to stay |
| Very old owner, taxes current, in care | Do not go deep (founder) |

**Value in the DPA lens is as-is value. Never after-repair value.** The founder, the book, the triage sheet, the staff handout and partner B all say so. The board does not compute or show an after-repair figure as value, does not use a wholesale percentage-of-repaired-value table, and labels the assessed value "assessed, unverified". The material records assessed values two to three times too high and several times too low. Hold three value fields and never merge them: as-is value with comparable sales and dates; assessed value with source and date; any online estimate (an upper bound only).

---

## 3. Evidence standards

These apply in both lenses. Each is a rule, not a setting.

1. **A name-only match is never evidence.** Not for heirs, not for liens or judgments, not for custody, not for death. Require the date of birth to the day, or a link between the person and an address tied to the property. Two different dates of birth on one record means identity is unconfirmed. Father and son of the same name, and senior, junior and third, are separate people. The material's own cautionary cases: a same-name family put under contract and caught three days before closing; a same-name woman in another state chased for weeks.
2. **Death status has three states: proven alive / proven dead / unproven,** with every source listed (source, date, date of birth) and a count of independent sources. There is no default to alive or to dead. A skip-trace "deceased" flag is one source. An obituary is one source and may be wrong or omit people. A family statement is one source. "Proven dead" needs two or more independent sources or one vital or court record.
3. **The owner's name is held per source** (tax roll, appraisal record, vesting deed, any suit) exactly as printed, with a mismatch flag. The tax-roll name is whom the county bills; it is not the owner. A mismatch is a lead, not something to merge away.
4. **Plaintiff-named defendants are a contact list, not verified heirs.** The founder says the lawyer appointed for unknown owners in a tax suit gets the family wrong about half the time (Texas). Store them as "named by plaintiff", apart from "owner per our research", with a "possibly wrongly joined" note. Do not abandon a file because the suit names strangers.
5. **Never infer "no mortgage" from delinquency.** A staff adviser warns that a mortgaged property can be on the tax list. Hold an open-mortgage field with three values: unknown / searched, none found / open (with date and lender). "No known mortgage" is not the same as "searched, none found".
6. **Every fact carries its source and its date.** No evidence field is shown without both.
7. **Occupancy from software alone is "unverified".** Street imagery older than 12 months is stale.
8. **A lien search is never shown as complete.** A vendor guest says county records cover about three quarters of what can go wrong and the rest is unrecorded municipal debt; that is one vendor's figure.
9. **Liens follow the person; deeds and taxes follow the parcel.** A judgment indexed under a prior owner's or an heir's name shows "same person: unconfirmed" until checked.
10. **A custody search is never complete.** A national jail or prison search misses people; a hit is a locate fact only when the county matches (decision 1.1(b)), and stronger when the date of birth also matches.
11. **Life-estate holders, occupants and tax payers are not owners** until a title document says so. Occupants who claim to be heirs must be shown to hold an interest (partner A).
12. **A course statement about North Carolina or South Carolina is a claim, not a rule,** until the law files confirm or replace it (section 9).
13. **The automated value needs a human check** before it feeds a decision.

---

## 4. Thresholds as settings

Every threshold below is a named, configurable setting that stores whose number it is. **Unless a row says DECIDED, the default shown is a proposal** drawn from the specs' "board setting" lines; the stricter and looser values are the speakers' own. No default is a blend.

| # | Setting | Default | Stricter option | Looser option | Whose numbers | Lens |
|---|---|---|---|---|---|---|
| 1 | Completed delinquent years for a tax-only lead (NC) | **DECIDED:** 2+; 2 to 4 highest; 5+ labelled, rank unchanged | 3+ (staff adviser's joint-venture screen; guest operator in NC wants 3+ consistently) | None needed: the scope guard already passes any row with another signal | Founder and book: two to three years, never the first. Partner A: about 20% of deals at 1 to 2 years, 60% at 2 to 4, 20% at 5+ | DPA |
| 2 | South Carolina tax stage | **PENDING OWNER DECISION** (1.3). Year rule not applied to SC rows | n/a | n/a | SC law file | Both |
| 3 | Tax arrears in dollars | No dollar floor. Show dollars and dollars as a share of as-is value | $10K to $15K floor (founder's list cut) | None | Founder. A graduate says NC balances do not grow large enough to push owners, so years, not dollars, are the gate | DPA |
| 4 | "Equity at risk" flag: arrears above a share of value | Share not set (**proposal**; the material gives no percentage). Never a reject on land or commercial | n/a | n/a | Spec proposal | Both |
| 5 | **Require deceased owner** | **Off.** Death is a strong positive, never a gate | On: living-owner rows hidden in the DPA lens only | n/a | Off = founder, partner B, partner C. On = partner A | DPA |
| 6 | Living owner, clean title, sale dated | Shown in the foreclosure lens only, never scored with DPA signals; any living owner with an order of sale or sale date and enough equity | Only where the owner does not occupy and an order of sale or default judgment exists | n/a | Default = founder, partner B, staff adviser. Stricter = partner A | Foreclosure |
| 7 | Time since death | Top score at 3+ years; no minimum beyond "not within weeks" | Minimum 3 years | 90 days, as a watch list only | 3 to 4+ years = partner A; "years" = founder; 90 days = a vendor guest | DPA |
| 8 | Owner or heir count | **Soft cap; never auto-reject.** Caution above 5, strong caution at 10+ (bands are a **proposal**), relaxing as value rises. **Always show equity per owner beside the count** | Caution above 3 (staff adviser) or 4 (founder today; a fourth partner's 1 to 4) | Caution above 15 (triage sheet) | Partner C: about five is fine. Partner A: as few as possible, average 1.8. Founder: has done 20-owner and 60-plus-owner files; calls it a personal choice that scales with value. Book: not ten owners for a small sum | DPA |
| 9 | Equity per owner | Caution under $50K per owner | n/a | n/a | Partner A | DPA |
| 10 | **Value floor** (as-is) | $80K | $200K or $250K | $40K; below this, exclude | $80K to $90K = partner A. $200K and $250K = founder's list filters. $40K = founder's "not even free" line. Partner B: $30K with a title mess is a no. **Not fixed: a setting per county and asset type** (land may need its own; **proposal**) | Both |
| 11 | Value ceiling | None | About $700K, as a beginner preset | n/a | Founder; the figure is garbled in the transcript | Both |
| 12 | **Spread / estimated net equity** (as-is less taxes, liens, mortgages, selling cost, cure cost) | Top tier $100K+; low tier under $50K | $100K minimum | $20K | $100K = founder, partner A. $50K = triage sheet, partner B's base hit. $20K = a guest operator | Both |
| 13 | Assessed-value haircut for sorting | 0.6 to 0.8 of assessed, labelled "assessed, unverified" | 0.6 | 0.8 | Partner A. Never drop a row only because taxes exceed assessed value (founder) | Both |
| 14 | **Market size** | A county tier field (large metro / secondary / small / rural) as a mild rank modifier (**proposal**). No county excluded | Founder's screen: metro area above 200,000 people, median value above $200K, a state's three largest cities | No modifier | Founder gives the firm screen and also says market choice barely matters when calling the largest accounts. A guest operator does well in a 60,000-person county | Both |
| 15 | **Occupancy** | Field: vacant / occupied by a non-owner / occupied by an interest holder / unknown, plus "willing to sell: unknown / yes / no". Occupied by an interest holder = strong caution and ranked down in the DPA lens; never auto-rejected; never excluded from the foreclosure lens. Vacant ranks up. Non-owner occupant = a cost line only | Hide rows occupied by an interest holder (DPA lens only) | No rank change | Founder: will not work an owner-occupant who holds a share and wants to stay. Partner A and staff adviser: exclude. Triage sheet: a hostile owner-occupant is a HARD STOP. Guest operator in NC: ranks occupied down, absentee and vacant up | Both |
| 16 | **Entity owners** | Ranked down by default; long-dissolved, long-untouched entities ranked up as lead type D6 | Hide active entities | n/a | Down-rank = founder and partners. D6 = a fourth partner, partner B | DPA |
| 17 | Recent entity acquirer | Exclude an entity that took title within 24 months, unless dissolved or its principal is dead (**proposal**: the material gives no number) | Longer window | Flag only | Staff adviser gives the rule; the window is the spec's | Both |
| 18 | **Vacant land and asset type** | Asset type is a field, never a default filter. Vacant alone adds nothing | n/a | n/a | Founder, partner A, staff adviser: do not filter by type | Both |
| 19 | **Landlocked** | Caution label "landlocked: unverified", plus an access field (frontage / recorded easement / none found / unverified). No published rate | Hard stop when equity is under the floor | n/a | Stricter = triage sheet (no legal access and low equity). A guest attorney says 95% of investors should walk; partner B works them. The founder gave two different rates for "not really landlocked", so neither is used | DPA |
| 20 | Government and federal liens | Caution label "slow", with the amount; never dropped | Hard stop | n/a | Founder avoids federal liens on a fast turn. Triage sheet prints government liens under both CAUTION and HARD STOP | Both |
| 21 | Minor heirs; capacity concern; life estate in chain | Caution label | Exclude | n/a | Founder contracts and proceeds; staff adviser avoids | DPA |
| 22 | Weight of estate naming | Positive, with "expect competition" label | Rank above no-marker deaths | Rank below no-marker deaths | Above = partner B, a guest operator. Below = partner A | DPA |
| 23 | **Research time before the first call** | A 15-second dismiss view (value, years, owner status, occupancy, owner count), then first-call facts on one screen readable in under 10 minutes; "call now" prompt at the limit | 10 minutes | 20 minutes | 10 minutes = staff adviser, and one founder remark. About 20 minutes = founder and book. About 15 minutes = triage sheet. 10 to 15 minutes a record = partner A | Both |
| 24 | **Shortlist percentile** | Top 10 to 15% within each lens and county, released in batches of about 50 properties or a top 25 to 30 per person | Top 10% | Top 15% | Founder's test of a vendor score: real deals sat above the 90th percentile, then he loosened to about the 85th. He gave no recall or false-positive figure | Both |
| 25 | Minimum days to sale | None. Competition warning inside about two weeks (**proposal**) | 7+ days | n/a | 7 days = partner A. A guest operator calls two weeks too short | Foreclosure |
| 26 | When to pay the taxes | Reminder only: show share held, days to sale and tax balance on one line. Strict gate: no payment until all interests are under deed or contract | n/a | Pay or enter a plan once a sale is near and a stated share is held | Strict = staff adviser, and the founder on his largest file. Pay first = the founder's outside attorney | Both |
| 27 | List refresh | Delinquent roll at least yearly, plus "still unpaid; who paid" before any call. Sale lists daily. Keep every year's roll | Monthly | Yearly | Yearly = founder. Monthly = a graduate. Daily sale pulls = staff adviser, vendor guest | Both |
| 28 | Resale assumption | 0.85 of as-is value | 0.75 to 0.80 | 0.90 | Book: 85 to 90 cents. Partner B: plan on 80%. Listing staff: 80 to 85 | Both |
| 29 | Selling cost | 7% | 10% | 6% | 7% = partner B, staff adviser. About 10% = founder. The two specs give different defaults (7% and about 10%); **the default is a proposal** | Both |
| 30 | Cure cost presets | Affidavit route about $5K; probate $5K to $10K; litigation $25K+ | n/a | n/a | Founder's spoken figures. Triage sheet: under $2,500 clean, $2,500 to $25,000 caution, $25,000+ hard stop. Not NC or SC costs | DPA |
| 31 | Cure time presets | Shown as speakers' figures only | n/a | n/a | Founder: 120 to 150 days target. Triage sheet: under 60 days clean, over six months hard stop. Guest operator in NC: one to two years on average, about a tenth within 90 days (one operator's data point) | DPA |
| 32 | Contact attempt cap per person | Counter with a cap | 5 | 10 | Founder's own harassment line is 15 calls and 4 to 5 visits; the cap sits below it | Both |
| 33 | Code enforcement | Visible field and optional filter | n/a | A "problem count" column for sorting | Against requiring it = founder, partner A. Problem count = partner C | DPA |
| 34 | Divorce window | **DECIDED:** after purchase, within 5 years | n/a | n/a | Owner. The material gives no window | DPA |
| 35 | Custody match | **DECIDED:** county must match | Also require date of birth | n/a | Owner. Investigator guests want date of birth as well | Both |

Purchase price is not a scoring input. If a reference band is shown, it is partner B's scale on as-is value by owner count (up to about half for a clean sole owner, about 30% with around four heirs, 15 to 20% with infighting), labelled as his; the book's range is 10 to 50 cents on the as-is dollar. The board makes no automatic offer.

---

## 5. North Carolina and South Carolina legal values

Taken only from `docs/law/NC_LAW_REFERENCE.md` and `docs/law/SC_LAW_REFERENCE.md`. Research reference, not legal advice. No Texas value appears here. Where a value is the law file's own inference or a board convention, it says so.

### 5.1 North Carolina

**Tax delinquency and tax foreclosure**

| Value | North Carolina | Citation |
|---|---|---|
| Lien date | 1 January of the tax year | G.S. 105-355(a), 105-285(d) |
| Due date | 1 September | G.S. 105-360(a) |
| Delinquent date | 6 January of the next year | G.S. 105-360(a), 105-365.1(a)(1) |
| Interest | 2% on 6 January, then 0.75% a month or part-month from 1 February | G.S. 105-360(a) |
| Completed delinquent year | Tax year Y still unpaid after 30 June of Y+1. **Board convention (a setting), not statute**; delinquency itself begins 6 January of Y+1, but counting from that day would call a bill one day late a completed year. Stricter option: 12 months after 6 January. Looser option: 6 January itself | G.S. 105-360, 105-369(c) |
| Lien advertisement | Between 1 March and 30 June | G.S. 105-369(c) |
| Enforcement limit | 10 years from the due date; drop older tax years from "owed" | G.S. 105-378(a) |
| Mortgage-style foreclosure | A lawsuit; no fixed clock | G.S. 105-374 |
| In rem foreclosure | Notice at least 30 days before docketing; execution 3 months to 2 years after indexing; sheriff's sale on 30 days' notice. Board value: earliest sale = docket date + 3 months + 30 days | G.S. 105-375(b), (c), (i) |
| Upset bid | 10 days from the report of sale, restarting on each upset bid; at least 5% higher, minimum $750 | G.S. 1-339.25, 1-339.64, 105-374(o) |
| Redemption after the sale closes | None | G.S. 105-374(e), (p) |
| Effect of the tax sale on other liens | Conveys free of mortgages, judgments and other liens, with the exceptions the statute lists | G.S. 105-374(k), 105-375(i) |

**Mortgage foreclosure**

| Value | North Carolina | Citation |
|---|---|---|
| Type | Power of sale with a hearing before the clerk of superior court | G.S. 45-21.16 |
| Pre-notice | 45 days before filing (owner-occupied home loans) | G.S. 45-102 |
| Notice of hearing | 10 days (20 if posted) | G.S. 45-21.16(a) |
| Notice of sale | Posted 20 days | G.S. 45-21.17 |
| Upset period | 10 days, restarting | G.S. 45-21.27 |
| Last day the owner can pay off (and so still sell) | Until the upset period expires | G.S. 45-21.20 |
| After that | Rights fixed; no redemption | G.S. 45-21.29A |
| Appeal from the clerk | 10 days | G.S. 45-21.16(d1) |

**Surplus**

| Value | North Carolina | Citation |
|---|---|---|
| Holder | Clerk of superior court of the sale county; presumed abandoned after 1 year and sent to the State Treasurer | G.S. 45-21.31(b), 1-339.70(c), 116B-53(c)(12) |
| How claimed | Special proceeding naming every other known claimant; a co-owner recovers their own share, after junior liens | G.S. 45-21.32, 1-339.71 |
| **Finder fee cap** | The lesser of $1,000 or 20%; agreements void from the date funds are distributable until 24 months after they reach the Treasurer; attorney exception (as amended, effective 7 July 2026) | G.S. 116B-78, 116B-78.1 |

**Liens and notices**

| Value | North Carolina | Citation |
|---|---|---|
| Judgment lien | 10 years from entry; the lien is not renewed | G.S. 1-234, 1-306, 1-47(1) |
| State tax lien | 10 years from recording of the certificate, subject to tolling | G.S. 105-242(c) |
| Federal tax lien | 10 years from assessment; extensions not researched | 26 U.S.C. 6502(a)(1) |
| Lis pendens | Void unless service or publication begins within 60 days of cross-indexing; then lasts while the case is pending | G.S. 1-119(a), 1-120 |
| Recording | First to record wins | G.S. 47-18(a) |

**Death, heirs and co-owners**

| Value | North Carolina | Citation |
|---|---|---|
| Title at death | Vests in the heirs at death (intestate property) | G.S. 28A-15-2(b) |
| Two-year mark | After 2 years an unprobated will cannot defeat a buyer for value from the heirs; and if no notice to creditors was published in those 2 years, the heirs' sale is valid against estate creditors | G.S. 31-39(b), (d); 28A-17-12(b) |
| Under two years | The estate must be opened and the personal representative must join the deed after notice to creditors | G.S. 28A-17-12(a) |
| Outside bar on creditor claims | 3 years from death | G.S. 28A-19-3(f) |
| Will challenge | 3 years after probate | G.S. 31-32(a) |
| Spouse's intestate share of real property | 1/2 with one child; 1/3 with two or more; 1/2 with parents only; otherwise all | G.S. 29-14(a) |
| Spouse's elective life estate | In one third of the real property, or the home; 12 months after death if no estate is opened. The surviving spouse's signature is needed | G.S. 29-30(c), (h) |
| Small-estate affidavit | Does not move real property | G.S. 28A-25-1 |
| Affidavit of heirship | **No statute gives it legal effect for real property.** It is evidence a title insurer may or may not accept | NC law file, "could not confirm" item 7 |
| Heirs' own judgments | Run the judgment search on each heir | G.S. 1-234, 28A-15-2(b) |
| Partition | Uniform Partition of Heirs Property Act **not adopted**; a sale needs proof of substantial injury from division in kind | G.S. Chapter 46A; 46A-75 |
| Quiet title | Civil action; unknown heirs served by publication, 3 weekly publications, 40 days to answer | G.S. 41-10; Rule 4(j1), G.S. 1A-1 |
| Medicaid recovery | A claim against the estate (sixth class), not a recorded lien | G.S. 108A-70.5, 28A-19-6 |

**Entities, tax relief, closing, outreach**

| Value | North Carolina | Citation |
|---|---|---|
| Dissolved entity | Can still convey while winding up; reinstatement relates back | G.S. 57D-6-07(e), 55-14-05(b)(1), 55-14-22(c) |
| Elderly or disabled exclusion; disabled-veteran exclusion | No payback at death | G.S. 105-277.1, 105-277.1C |
| Circuit-breaker deferral | The last 3 fiscal years of deferred tax, with interest, fall due at death, transfer or move-out | G.S. 105-277.1B(h), (i) |
| Deed and closing | A North Carolina attorney must prepare the deed and handle the legal side of the closing | G.S. 84-2.1, 84-4 |
| Excise tax | $2 per $1,000 of price, paid by the seller | G.S. 105-228.30(a) |
| Foreclosure-rescue rule | An offer that leaves an owner in foreclosure in the home (leaseback or buy-back) is restricted: at least 50% of appraised value and the statutory contract | G.S. 75-120 to 75-122 |
| Do Not Call | Covers calls and texts; 8 a.m. to 9 p.m. only; no spoofed caller ID | G.S. 75-101, 75-102 |
| Adverse possession (reference only) | 20 years; 7 under colour of title | G.S. 1-40, 1-38 |

### 5.2 South Carolina

**Tax delinquency and tax sale**

| Value | South Carolina | Citation |
|---|---|---|
| Lien date | 31 December for taxes payable the next year | § 12-49-20 |
| Due window | 30 September to 15 January | § 12-45-70 |
| Penalties | 3% on 16 January; +7% on 2 February; +5% on 17 March (15% in all); execution then issues | § 12-45-180 |
| Delinquent for enforcement | From 17 March of the year after the tax year. Do not flag a current-year bill before that | § 12-45-180 |
| Route | The county sells the property itself; no lawsuit | § 12-51-40, § 12-51-50 |
| Notice | Notice from 1 April; certified notice after 30 days; three weekly advertisements | § 12-51-40 |
| Sale season | Usually October to December (county pages, not statute) | county pages |
| No outside bidder | The Forfeited Land Commission is the mandatory opening bidder | § 12-51-55, § 12-59-40 |
| Redemption | 12 months; the owner, a grantee from the owner, a mortgagee or a judgment creditor may redeem; interest 3%, 6%, 9% or 12% of the bid by quarter | § 12-51-90 |
| Tax title | About 30 days after redemption ends; challenge barred 2 years from the sale | § 12-51-130, § 12-51-160 |
| Sale in a dead owner's name | Expressly authorised; an unprobated estate gets no special protection | § 12-51-40(f) |
| Mortgage holder | A mortgagee that filed its list and did not get 45 days' notice keeps its mortgage through the sale | § 12-49-1120, -1150, -1180; § 12-51-140 |
| Commission-held land | The former owner may sell with the Commission's approval for 5 years after redemption ends | § 12-59-50, § 12-59-60 |
| County tax collectable | 10 years from assessment | § 12-54-85(E) |

**Mortgage foreclosure**

| Value | South Carolina | Citation |
|---|---|---|
| Type | Judicial only; referred to the master in equity | § 29-3-630; Rule 71, SCRCP |
| Advertising | 3 weeks | § 15-39-650 |
| Sale day | First Monday of the month (Tuesday if a holiday) | § 15-39-680 |
| Bidding after the sale | Stays open 30 days **only if a deficiency is sought**; none if waived. The notice of sale says which | § 15-39-720, § 15-39-760 |
| Redemption after the sale | None found | SC law file |
| Appraisal petition (deficiency) | 30 days after the sale | § 29-3-680 |
| Lis pendens | 60 days to serve; lasts 5 years; may be refiled | § 15-11-30, § 15-11-50 |

**Surplus**

| Value | South Carolina | Citation |
|---|---|---|
| Tax-sale overage | Belongs to the owner of record immediately before redemption ends; payable 90 days after the deed; passes to the county 5 years after the sale | § 12-51-130, § 12-51-60 |
| Foreclosure surplus | Held by the master; only a party or a lienholder at the time of sale may claim; 45 days from the master's report | Rule 71(c), SCRCP |
| **Finder fees** | 15% cap, and agreements in the first 24 months unenforceable, **only for funds held by the State Treasurer** as unclaimed property. No cap found for tax overage or court-held surplus | § 27-18-360 |

**Liens**

| Value | South Carolina | Citation |
|---|---|---|
| Judgment lien | 10 years from the judgment; no renewal | § 15-35-810, § 15-39-30 |
| State tax lien | 10 years from filing | § 12-54-120 |
| Federal tax lien | 10 years from assessment unless refiled | 26 U.S.C. § 6502 |

**Death, heirs and co-owners**

| Value | South Carolina | Citation |
|---|---|---|
| Title at death | Passes to heirs or devisees at death, subject to administration and creditors | § 62-3-101 |
| Time limit to probate | 10 years from death; after that intestacy is fixed | § 62-3-108 |
| Creditor claims | Barred 1 year after death (8 months after publication, if earlier). Mortgages and recorded liens survive | § 62-3-803 |
| Clean route | Estate opened, deed of distribution recorded, then a deed from the distributee | § 62-3-907, § 62-3-910 |
| Small estate | $45,000, personal property only; never moves the house | § 62-3-1201, § 62-3-1203 |
| Spouse's intestate share | All if no issue; one half if issue | § 62-2-102 |
| Elective share | One third of the probate estate; later of 8 months after death or 6 months after probate | § 62-2-201, § 62-2-205 |
| Partition | Uniform Partition of Heirs' Property Act adopted, effective 1 January 2017: appraisal, co-tenant buyout, open-market sale | § 15-61-310 to -420 |
| Quiet title | Referred to a master or special referee; 3 weeks' publication; judgment open to attack for 3 years | § 15-67-30 to -90 |
| Medicaid recovery | Claim against the estate; deferred while a spouse or a minor or disabled child survives. The 1-year claim window is the law file's inference | § 43-7-460, § 62-3-803 |
| Adverse possession (reference only) | 10 years | § 15-67-210, § 15-3-340 |

**Entities, tax relief, closing, outreach**

| Value | South Carolina | Citation |
|---|---|---|
| Dissolved entity | Can convey while winding up. Company reinstatement only within 2 years; corporation at any time | § 33-44-811; § 33-14-220 |
| Homestead exemption | First $50,000 of value (65+, disabled or blind); 25% penalty if a change is not reported | § 12-37-250, § 12-37-255 |
| Deferral programme | None found | SC law file |
| Assessment ratio | A switch from 4% to 6% on a formerly owner-occupied house is a death or vacancy signal | § 12-43-220(c) |
| Closing | An attorney must supervise the title search, documents, closing and recording (court-made rule) | *State v. Buyers Service Co.*; *Doe v. McMaster* |
| Deed formalities | Two witnesses plus notary | § 27-7-10, § 30-5-30 |
| Deed recording fee | $1.85 per $500 | § 12-24-10, § 12-24-90 |
| Telephone solicitation | 8 a.m. to 9 p.m. only; Do Not Call registry; required disclosures | § 37-21-30, § 37-21-70 |
| Foreclosure-rescue statute | None found (absence not proven) | SC law file |

### 5.3 What the law files could not confirm

Until confirmed, each of these shows on the board as "not confirmed", never as a value.

**North Carolina**
1. The date tax bills are mailed, county by county.
2. The typical (not minimum) time from delinquency to tax sale, and how many counties use in rem, mortgage-style or outside counsel.
3. The cut-off for paying off an in rem tax judgment after the sheriff's sale but before the upset period ends.
4. The order of priority among surplus claimants, and whether an heir's judgment creditor can reach surplus.
5. Whether the finder-fee statute covers surplus still held by a clerk.
6. Any deadline to claim surplus from the clerk.
7. Any statute recognising an affidavit of heirship for real property; what title insurers actually require.
8. Whether title insurers insure through a quitclaim deed from heirs.
9. Entireties property and one spouse's judgment.
10. Federal tax lien extension, refiling and release rules.
11. Deed-of-trust lien expiry where no maturity date is stated.
12. Typical timelines for partition and quiet title.
13. Whether a non-lawyer may prepare a deed for their own transaction.
14. Local land-transfer taxes in the few counties that have them.
15. The current income limit for the elderly exclusion and circuit breaker.
16. Whether Do Not Call covers an offer to buy.
17. Court portal coverage and bot checks; register of deeds access by county.
18. Mecklenburg County practice (taken from a summary, not a full read).

**South Carolina**
1. The typical mortgage foreclosure timeline from filing to sale.
2. Time to answer a complaint; guardian ad litem for unknown heirs.
3. Typical quiet-title and partition durations.
4. Whether title insurers accept an affidavit of heirship or insure through a quitclaim from heirs. No statute recognises a recorded heirship affidavit for real property.
5. Everyday use of general warranty, special warranty and quitclaim deeds.
6. The court decision behind a guest's surplus story.
7. Whether the 15% finder cap reaches tax-sale overage held by a county.
8. Whether an assignment of tax-sale overage needs a particular form.
9. Two of the court opinions behind the attorney-closing rule (not read in full).
10. The opinion on non-renewal of judgments (the 10-year periods themselves were read).
11. Whether an heir's existing judgment attaches to inherited land (inferred, no case read).
12. How Medicaid's deferral interacts with the one-year creditor bar.
13. Any foreclosure-rescue or equity-purchase statute.
14. Whether "telephone solicitation" covers an offer to buy.
15. Federal tax lien refiling and the federal redemption right after a sale.
16. Deed recording fee exemptions.
17. The dates county tax bills are actually mailed.
18. Which county record systems sit behind a login or bot check.
19. Dower and any constitutional homestead right against a buyer.
20. Current county-by-county tax sale dates.

---

## 6. Scoring

### 6.1 The position

**A score shortlists. A person decides.** This is the material's own position: partner A says nobody can filter the best deals to the top, only cut the count; a graduate and the founder agree that software is a data filter, not a deal vetter; the founder says decision trees and risk models have struggled because on a layered file the price changes the answer.

### 6.2 Rules

1. **Do not sum distress categories into one rank.** No "distress count" in the default view.
2. **Show each fact separately,** with its source and date.
3. **Two lanes, two scores, never one blended number.** A parcel can sit in both.
4. **A prospect becomes a lead only on a person's grade** with a written reason. A machine score alone never moves a row to "lead".
5. **Labels never change rank.** Rank order must be identical with labels on or off. Labels: 5+ years; double-digit owners; entity owner; landlocked; government lien; "simple profile, expect competition"; "top of the arrears list, likely already called"; uninsured at purchase; litigation other than a tax suit or foreclosure; planned cure is quiet title against heirs. (Occupancy by an interest holder is different: it is a caution that ranks down in the DPA lens by default; see setting 15.)
6. **Keep every row.** A row below the cut, refused or disqualified stays on the board with its history and, where relevant, a revisit date.
7. **Weights are not in the material.** Any weights the board uses are the board's own and must be shown as such.

### 6.3 Where the training material conflicts on stacking

Said plainly: the course does not speak with one voice on stacked signals.

| Against stacking | For stacking |
|---|---|
| Partner A does not stack pain points (for example code enforcement on the tax list) and does not pre-filter by property type or by estate naming | Partner C uses co-occurring problems as the go signal: owners plus debts, or owners plus conflict, is a call; one problem alone is weak |
| The founder: layering in code liens strips out good deals that have no code lien | Guest operators stack tax delinquency with code violations, with an open mortgage, and with estate naming |
| The book: no merged multi-provider list | The guest operator in North Carolina ranks 1 to 5 on several inputs at once |
| The founder: a layer count cannot be scored alone, because price changes the answer | Two staff advisers endorse code lists; a graduate's system grades A to F from many facts |

The earlier version of this file said stacking is simply not the method. That overstated one side. What the material supports is narrower: do not **require** a second list, do not **sum** categories into a rank, and do show co-occurring problems as separate visible facts. A sortable "problem count" column is the looser option, on partner C's authority.

### 6.4 The two-lane design is a PROPOSAL awaiting the owner

No speaker laid this out as one method. It is the spec writers' way of honouring both sides of 6.3 and the owner's separation of the two lenses.

| Step | Proposal |
|---|---|
| 1. Gate | One row per parcel, joined on parcel ID. As-is value floor and optional ceiling. Status exits: paid, on a payment plan, deferred or exempt, owner actively dealing with it. Tax-only rows: the year rule. A row with a title fact or a foreclosure stage passes whatever the years |
| 2. Two lanes | **DPA lane** ranks on: title fact present, then equity after taxes and recorded liens, then workability (owner count against value; absentee and vacant up; occupying heir down), then time since death (years over months). **Foreclosure lane** ranks on days to sale and equity; a new sale date raises an alert the same day |
| 3. Shortlist | By percentile within each lane and county, not by a fixed score (setting 24) |
| 4. Person reads | Each shortlisted file, for the time in setting 23, and records: the fact pattern in a sentence or two; a grade with a written reason; the triage result with any hard stop named |
| 5. Labels | As rule 5 above |
| 6. History | Rows below the cut stay; yearly roll snapshots are kept so repeat and paid-then-lapsed delinquency can be seen |

The triage sheet is offered as a **view** on a file, not as the rank: ten checkpoints, each CLEAN / CAUTION / HARD STOP; 8 or more clean is "call", 3 to 5 cautions is "work it", any hard stop is "walk". Where the sheet gives no result for a tally (for example six clean with two cautions), show "unrated". Keep "where the discount comes from" (the title or tax problem) apart from "ease of closing" (the triage reading).

### 6.5 Validate before trusting

No scoring version becomes the default until these have been run and reported.

| # | Validation | Why |
|---|---|---|
| V1 | **Back-test.** Build a truth set of known-good files (closed deals if any; otherwise files a person has fully verified) and measure where they fall in the scored list. Report recall at the 90th and 85th percentile | The founder back-tested a vendor score against 200 of his own purchases but reported no recall |
| V2 | False positives: of the top slice, what share a reader grades A or B | He gave none |
| V3 | **Per-county dead-owner share sanity check.** On a filtered delinquent list the founder expects half or more of owners to be dead (Texas). A list or filter far below that means death detection is incomplete, not that the list is clean. North Carolina and South Carolina base rates are unknown and must be measured per county, not assumed | Partner A: a filter that finds 30 dead owners in 4,700 rows is wrong |
| V4 | **Hand-check each automated flag** on a sample before it feeds a score: deceased flag, occupancy flag, assessor owner name, assessed value, suit party names, skip-trace relatives | Section 3 |
| V5 | Out-of-sample, county by county, North Carolina and South Carolina separately | Arrears behave differently in NC per one graduate; SC tax sales work differently |
| V6 | Track outcomes per lane and grade: conversations per first interest obtained, connect rate | The founder's yardstick is conversations per deal (about 20 to 25 as the norm, about 5 for the deepest researcher; Texas) |
| V7 | Do not automate further until a set of files has been verified or closed by hand against the target | Founder: do a dozen by hand first |
| V8 | Hold a scoring version two to three months before judging it; do not retune after each refusal | Founder |

A vendor's scoring figures are the vendor's unaudited claims. The founder's own validation was unfinished when recorded. Neither is a proven result.

---

### Calling before the Do Not Call check (owner, 2026-12-27)

On their lawyer's advice the owner treats a number with no Do Not Call answer as callable for now.
The check is still to be done. A number known to be on the registry or the company's own list, or
marked do-not-dial, is still blocked. `CALL_REQUIRES_DNC=1` restores the old rule.

### Owner decisions, 2026-12-27 (second set)

Where these differ from a proposal elsewhere in this file, these win. What is in code is listed below.

- HOT does not require two stacked problems.
- NC rows with an unknown number of unpaid tax years are all held until the data pull establishes it.
- A vacant lot alone does not lift a row to WARM; show it as a label. (2026-12-28: a lot that also
  owes 2+ years of taxes, or has an heir or estate fact, stays WARM.)
- An entity that took title within 24 months is labelled, not removed.
- Missing addresses are filled from sources other than HUD data.
- No automatic texts or call openers until the board is finished. Letters are revisited then.
- The $7,000 floor for a big old tax bill stays.
- Resale is assumed at 0.85 of as-is value.
- Registry liens get their own category.
- A name-only match stops counting only after every available second check has been tried (address or
  mailing link, date of birth, parcel or deed link) and none confirms it. It stays visible, marked not confirmed.

In code (`distress_score.py`, takes effect at the next re-score):

- Unknown NC years: the tax signal and the tax balance are held, on any row type, with the one-year
  rule's exemption (death or estate fact, life estate, or a sale stage); an exempted row says so.
  `TAX_UNKNOWN_YEARS_HOLD=0` restores the old rule.
- Vacant lot: it cannot be what lifts a row to WARM. Heir-estate parcels keep the 12/24 score.
- Recent entity owner, vacant lot: `labels`. Owner count above 5 (strong from 10), government lien,
  life estate (no points now), estate: `cautions`. Sale within 14 days: `sale_near`.
- Registry liens: `board_category` `registry_lien` (still scored). Surplus rows: not scored.
- HOT on one problem (in code 2026-12-28): one problem carries HOT when it is a record of weight 12
  or more (not an attribute such as a vacant lot or senior exemption, not a name match, not a divorce,
  not a debt figure with no problem signal beside it).
  Equity on a recorded fact, a usable mailing and no surviving senior lien are still required; a vacant
  lot beside tax signals only is still not HOT (2026-12-22). The weight line is the board's own.
- Bank-owned, listed, registry-site, personal-property and surplus rows have score 0 and stack 0
  (in code 2026-12-28); their facts stay. REO rows are labelled `bank_owned`.
- A non-lead row's signals, equity and mailing are dropped before its parcel is grouped; only facts
  that hold a tier down (stay, ended sale, senior lien, SC tax sale) are still read from it.
- SC parcel whose only problem is property tax: not HOT before the in_execution stage (17 March).
- An asking price (retail or listing source, labelled or not) is never a recorded debt.
- The dashboard hides a `registry_site` row only when `raw.registry_site_verified` is true.
- Name-only matches (name resolver, lis pendens resolver, court-index probate, probate search,
  obituary) are labelled name-based. None is demoted yet. County-roll heir wording is a record.

### Estate property, owner mails elsewhere (owner, 2026-12-28)

An estate property whose owner's mail goes elsewhere is **WARM**, labelled **"death not verified"**,
only with solid proof.

Proof (any one):

- county heir-roll records (a life-estate entry on the roll is not proof);
- a probate or estate case or notice;
- "heirs", "estate of" or "deceased" in the owner name (and the roll's "(HRS)", "EST OF", "DECD").

Not proof on their own: a life estate in the name, "et al" / "et ux", a bare life-event tag, a deed
keyword, an obituary match, an estate-sale listing, a bare word "ESTATE" without "of".

In code (`distress_score.py`, `estate_proof` and `_tier_floor`; takes effect at the next re-score):

- "Mail goes elsewhere" is the existing absentee test, or a usable out-of-state mailing even when
  the property has no house number. No new mailing source was added.
- A floor only: COLD to WARM. It never lowers a tier and never opens HOT.
- It does not lift a row held at COLD by an ended event, a surviving senior lien, the footprint
  cap, an unscored category or an SC tax sale. A tax hold does not block it.
- The row must have a parcel or a street address.
- Implementation choice, not an owner ruling: a case that reached the property only by a name
  search (name resolver, lis pendens resolver, probate search, court-index match) is not counted.
- The stack records `estate_proof`, `tier_floor: estate_absentee` and the label.
- Heir-estate parcels already scored keep their 12/24 score (`KEEP_SCORE_SOURCES`).

### Call-sheet checklists (owner approved 2026-12-27)

Checked by a person on the call sheet. **Neither list changes a score or a tier.** An item with no data is written "not checked", never "no".

**Value-add screen** (used to rank deals against each other; source: interview 008)
- [ ] Zoning allows a better use
- [ ] Land can be split, or is made of old lots of record
- [ ] Frontage on a second road
- [ ] A neighbouring strip could be bought or combined

**Heir traps** (check before treating a family tree as complete)
- [ ] Children from an earlier marriage (interviews 005, 008)
- [ ] Informally adopted or step children (interview 003)
- [ ] A spouse's disclaimer of interest in the probate file (interview 004)
- [ ] Any heir who caused the owner's death, who may be barred from inheriting (interview 007)

---

## 7. Fields the board must hold

From the specs' field table (146 rows; most are the note writers' derivations from the steps, a few are fields a speaker said they keep). This is the subset the rules above depend on.

"Lacks today" marks the eight field groups identified as missing from the board when this file was written. "Not audited" means this rewrite did not check the board for it; it does not mean the board has it.

| Group | Field | Used by | Lens | Board today |
|---|---|---|---|---|
| Parcel | Parcel ID as the join key, de-duplicated; per-year delinquent lines kept as a list | Everything | Both | Not audited |
| Parcel | List source, pull date, direct links to the assessor page, tax bill, deed and docket | Evidence rule 6 | Both | Not audited |
| Parcel | Other parcels in the same owner's, decedent's or family's name | Supporting signals | Both | Not audited |
| Tax | Years delinquent as an uncapped number; first unpaid year; "currently delinquent, confirmed on [date]" | Decision 1.1(a) | Both | Not audited |
| Tax | Yearly roll snapshots (repeat and paid-then-lapsed delinquency) | Scoring step 6 | DPA | Not audited |
| Tax | **Last tax payment date, amount and payer name**; payer's relation to the owner; flags "payer is not the owner" and "payments stopped at or near death" | Partner A's strongest tell | Both | **Lacks today** |
| Tax | Exemption, deferral or payment plan on the account | Leave-alone rules | Both | Not audited |
| Tax | **Every taxing unit's balance; each unit's law firm; every case number** on the parcel; flag more than one firm or suit | Complete "taxes owed"; who can hold a sale | Foreclosure | **Lacks today** |
| Foreclosure | **Foreclosure stage as separate states, each with its date**: tax delinquent only / lien advertised (NC) / suit filed or judgment docketed / order of sale / sale dated / sold with upset or redemption period open / sale final; mortgage: notice or lis pendens / hearing (NC) / sale noticed / sold. Date last re-checked | Section 2A | Foreclosure | **Lacks today** |
| Foreclosure | Foreclosure kind (tax or mortgage); judicial or power of sale; every lis pendens classified | Section 2A | Foreclosure | Not audited |
| Foreclosure | Parties "named by plaintiff", stored as people, each with service method and date and a "possibly wrongly joined" note; mismatch flag against our own owner research | Evidence rule 4 | Foreclosure | Not audited |
| Foreclosure | Sale date, days to sale, minimum bid, postponed or pulled count, intent at sale | F3 | Foreclosure | Not audited |
| Foreclosure | Open-mortgage field: unknown / searched, none found / open | Evidence rule 5 | Both | Not audited |
| Surplus | Sale date, debt, sale price, computed surplus, who holds it, claim filed | F5 | Foreclosure | Not audited |
| Value | As-is value with comparable sales and dates and "checked by a person"; assessed value with source and date; online estimate. Three fields, never merged | Section 2B | Both | Not audited |
| Value | Estimated net equity and equity per owner | Settings 9 and 12 | Both | Not audited |
| Land | Legal description; count of platted lots; acreage from deed, tax roll and survey separately; access status | D9; setting 19 | DPA | Not audited |
| Owner | Owner name exactly as printed on each source, with mismatch flag | Evidence rule 3 | Both | Not audited |
| Owner | Owner-name class (individual, co-owners, estate naming as a boolean plus the raw string, entity, trust) | D2 | DPA | Not audited |
| Owner | Entity status, last filing year, principal alive or dead; date the current owner took title | D6; setting 17 | DPA | Not audited |
| Owner | **Share held**: fractional share per owner, interest type (fee, life estate, remainder), share acquired so far, share committed. Shares sum to 100% or the gap is shown | Setting 26; D3 | Both | **Lacks today** |
| Chain | Vesting deed (reference, date, grantor, grantee, deed type); every later instrument; "deed out of owner found: yes/no" with search date; chain-break note | Break-in-chain test | Both | Not audited |
| Chain | Recorded memorandum of contract or competing interest | "Another buyer on file" | Both | Not audited |
| Liens | Liens and judgments as rows: type, holder, amount, recording date, against owner / prior owner / heir, same person confirmed, possibly expired (from section 5 periods). Count and dollar total shown separately | D7 | Both | Not audited |
| Death | Three-state death status with the evidence list and count of independent sources | Evidence rule 2 | DPA | Not audited |
| Death | **Date of death** (and place), date of birth, years since death | Setting 7; two-year mark (NC); ten-year and one-year marks (SC) | DPA | **Lacks today** |
| Death | **Probate search log** per decedent: names, counties, method, date, result including "none found" | Break-in-chain test | DPA | **Lacks today** |
| Death | Probate status per decedent: none found / open and moving / stalled or abandoned / closed with distribution / will recorded but never probated; whether the file was read | D1 | DPA | Not audited |
| Heirs | **Per-heir table**, not one owner field: name, relationship and its source, generation, share as a number, living or dead, date of birth to the day, location and custody, flags (minor, capacity, represented, hostile, occupant), contact status, judgment search result. Heir count stated and heir count verified as separate numbers | D3; evidence rule 1 | DPA | **Lacks today** |
| Occupancy | **Occupancy** by type, who, how verified and when; "willing to sell" | Setting 15 | Both | **Lacks today** |
| Contact | Phones with source and date; contact log per person; do-not-contact flag per number and per person | Section 8 | Both | Not audited |
| Contact | Custody: facility, county, release date, source; checked against heirs as well as owners | Decision 1.1(b) | Both | Not audited |
| Deal | Prospect or lead state; grade with written reason; triage result; revisit date on "said no", "not now", "parked", "disqualified" | Section 6 | Both | Not audited |
| Reference | State-law values as reference data, each with its citation, empty where section 5.3 says not confirmed | Section 5 | Both | Not audited |

---

## 8. Do not build

The course teaches, reports or leaves open a number of practices with no legal analysis, and its own speakers call some unlawful. **The board must not script, automate, template, score on, or prompt for any of them.** Each is a question for counsel in North Carolina and South Carolina, not a feature. "Taught as practice" means a speaker does it. It does not mean it is allowed.

**Contact**

| # | Do not build | Note |
|---|---|---|
| 1 | **Generated call scripts, openers, texts, or automated call or text sequences** | The board does not write what a caller says. It may store which approach a caller used as a free-text note. The founder himself says lists pushed through automated sequences give rubbish |
| 2 | **Pretext framing**: presenting the call as genealogy, estate recovery, an inheritance case or similar; lost-pet flyers, disguises, concealed cameras; obtaining account details or identity documents under a cover story | Taught as positioning by several speakers. The book itself says never pose as a contractor, lender or secret buyer |
| 3 | **Presenting do-not-contact numbers for calling**, or calling without a registry check | The founder and partner A say they do not check the list; that is their risk appetite, not the law. NC: G.S. 75-101, 75-102. SC: § 37-21-30, § 37-21-70. The board carries a do-not-contact flag per number and per person and does not present flagged numbers |
| 4 | Texts that do not identify the sender; automated calling or texting by a software agent | Consent rules are not addressed in the material |
| 5 | Contact past a harassment line | The founder's own line is 15 calls and 4 to 5 visits. Setting 32 sits below it |
| 6 | Pressure tactics: invented deadlines, invented third parties, listening in on a muted line, using a co-owner's bankruptcy as leverage | Guests present some of these without reservation |
| 7 | Posing as a debt buyer to a lender or collector; hiding a pending sale from a creditor; negotiating a judgment down without disclosing the property; withholding from the tax office that only some owners are held | Taught as tactics. The board never drafts a creditor message |
| 8 | Entering, forcing entry to, or filming at a property not controlled; surprise in-person cash approaches | Speakers report an arrest and weapons drawn |

**Payment, signing and documents**

| # | Do not build | Note |
|---|---|---|
| 9 | Any payment tied to testimony, or to a person who signs as a witness or affiant | The founder calls it illegal |
| 10 | Buying, or prompting a purchase, from a person in long-term care whose property is pledged for that care | The founder calls it fraud |
| 11 | Contracting with a minor or a person whose capacity is in doubt | |
| 12 | Home-made or false affidavits of heirship; any document drafted for owners or heirs | Both states require an attorney for the deed and closing (section 5). No statute in either state gives an heirship affidavit legal effect |
| 13 | "Fix your title for a fee" services | A non-attorney can only buy (a graduate) |
| 14 | Schemes that leave some heirs unpaid; deep-discount purchases from an estate's representative | One state's attorney general has acted on the first; the founder was sued over the second |
| 15 | Delaying recording to keep a deed from a lender's view | In North Carolina the first to record wins (G.S. 47-18) |
| 16 | **Foreclosure-rescue offers** that leave the owner in the home | Restricted in NC (G.S. 75-120 to 75-122) |

**Surplus funds**

| # | Do not build | Note |
|---|---|---|
| 17 | **Any surplus finder-fee workflow** | **North Carolina caps the fee at the lesser of $1,000 or 20% and voids agreements made during a set window (G.S. 116B-78).** **South Carolina: only a party or lienholder may claim foreclosure surplus (Rule 71(c)); the 15% cap applies only to Treasurer-held funds (§ 27-18-360); a guest reports a judge paying claimants directly and ignoring the finder's contract.** |
| 18 | Buying the right to surplus; buying a deed before a sale in order to collect a known surplus | Disputed even for Texas inside the material |
| 19 | Seller-facing surplus estimates | Internal estimate only (section 2A) |

**Data**

| # | Do not build | Note |
|---|---|---|
| 20 | Any rule coded from another state's law | Section 0.3 rule 6 |
| 21 | Any default taken from a garbled or self-contradictory figure | Section 9 |
| 22 | A published "not really landlocked" rate | Two conflicting founder figures |
| 23 | Anything from the material's bankruptcy-restructuring guest | Every legal statement there is an unverified recollection by a non-attorney; the note writers flag two of his tactics as risky |

**Exposure the board shows as a caution** (risks the material states, not practices): buying without title insurance leaves the buyer carrying the risk; probate workarounds create lasting liability; quiet title cannot erase an heir's interest and a judgment without proper notice can be overturned; recorded instruments can be fraudulent; paying someone else's taxes may be a gift, not a claim (state law); do not take title to a possibly contaminated site before counsel.

---

## 9. Known contradictions and gaps, and corrections to the previous version

### 9.1 Contradictions inside the training material

| # | Subject | The conflict |
|---|---|---|
| 1 | Years delinquent | Founder: two to three, never the first. Partner A: 60% of deals at 2 to 4 years. A staff adviser: 60% at 1 to 2 years (probably misremembered). Guest operators: from 1 year to 15 to 20 years |
| 2 | Living owners | Partner A passes. The founder says that is not the lesson |
| 3 | Share of owners who are dead | The founder gives "at least half", "about half", 50 to 70%, 70 to 90% and 80% in different sessions |
| 4 | Stacking | Section 6.3 |
| 5 | Owner count | Triage sheet prints more than 15 as a hard stop; the founder has done 60-plus; today he prefers four or fewer |
| 6 | Value floor | $250K, $200K, $80K to $90K, $40K, and the founder's own firm buying cheap lots |
| 7 | Estate naming | Act on it (partner B) versus prefer no-marker deaths (partner A) |
| 8 | Which list to start on | Filed suits first (partner A) versus plain delinquent first (partner C, founder) |
| 9 | Buying at auction | Book: the business was not built at auctions. Founder: he bid in the past and stopped on purpose. Founder again: his office does go when it already has the information. So auctions are not outside the model; they are not the default |
| 10 | Research before the first call | 2 minutes to an hour, by speaker (setting 23) |
| 11 | When to pay the taxes | Never before holding everything, versus pay first |
| 12 | Landlocked rate | "A little under half" and "about one in five", both the founder |
| 13 | Triage sheet | Says eleven checkpoints and scores ten. Prints governmental liens under both CAUTION and HARD STOP. Its first hard stop, "low equity or more than 15 owners", does not say whether one or both is needed. Gives no result for some tallies |
| 14 | Opener and disclosure | Many versions; the board takes no side and writes none (section 8) |
| 15 | Texas surplus fee cap | Stated four ways. Not used |
| 16 | Deal stories | The same deals are told with different numbers. None is a calibration figure |
| 17 | Inside the specs | One spec's board list suggests showing an opener "suited to the lens", including genealogy wording; another spec forbids generating openers and that framing. **This file follows the prohibition** |
| 18 | Selling cost default | 7% in one spec, about 10% in another (setting 29) |

Garbled figures not used anywhere: the founder's value ceiling (shown in setting 11 only as an optional preset, marked garbled); partner A's "ideal" heir count; the book's printed legal budget; a per-owner purchase figure that does not reconcile with its own percentage.

### 9.2 Course statements about the Carolinas, checked against the law files

| Course statement | Speaker | Law file |
|---|---|---|
| North Carolina is an "alternative to probate" state where an affidavit of heirship does the job | Founder (in passing); two guests | Not supported as stated. Title vests in heirs at death (G.S. 28A-15-2(b)); no statute gives the affidavit legal effect |
| In NC no probate is needed once the owner has been dead two years | Guest operator | Partly right: the two-year mark is real (G.S. 31-39, 28A-17-12). The buyer still takes subject to liens, tax claims, the heirs' own judgments and the spouse's election |
| NC judgments last ten years and can be renewed | Guest operator | Ten years confirmed; the lien is not renewed (G.S. 1-234, 1-47(1)) |
| NC intestate spouse takes one third, children two thirds | Guest operator | Only with two or more children (G.S. 29-14) |
| NC has not adopted the heirs' property partition act | Guest operator | Confirmed |
| A property on an NC tax-foreclosure list is about six months from sale (the founder had assumed about three weeks) | Guest operator | A floor for the fastest in rem path, not a forecast. Three weeks is Texas |
| A part-owner can collect NC excess proceeds | Guest operator | Their own share, after junior liens |
| South Carolina is a tax-lien state | Guest operator | Wrong label: the county sells the property with a 12-month redemption. His practical point (no lawsuit, no way to shorten the year) holds |
| An SC judge ignored a surplus finder's contract | Guest operator | Consistent with Rule 71(c); the case itself was not found |
| SC quiet title goes to a special referee and can take two years | Graduate | Referee confirmed (§ 15-67-60); two years is one case |
| A will must be probated within "two to four years in most states"; Medicaid collects within four years | Founder | NC: 2-year buyer protection, 3-year outside bar. SC: 10 years to probate, 1-year creditor bar |
| Redemption after a tax sale at a set premium | Staff adviser, attendees (Texas) | NC: none after the upset period. SC: 12 months at 3 to 12% of the bid |
| A co-owner cannot clean its own title by bidding; paying a co-owner's taxes creates a claim | Founder; his outside attorney (Texas) | Not confirmed for either state |
| "The Carolinas" have favourable subdivision laws | Founder | Not in the law files |

### 9.3 Gaps in the source material

- One bootcamp session transcript is cut short; the market-selection checklist promised in it is missing. Another recording has a gap.
- Some transcripts have no speaker labels; a few attributions between the founder and a partner are the note writers' reading.
- The founder's score validation gives no formula, weights, recall or false-positive rate.
- No NC or SC statute, form or county procedure is cited anywhere in the course.
- Questions the course left unanswered include whether NC title insurers insure through a quitclaim, and how to structure a three-heir NC file.

### 9.4 Corrections to the previous version of this file

| The previous version said | Corrected to | Section |
|---|---|---|
| More than 15 owners is a hard stop | No hard stop on count. A soft cap, scaled by value, with equity per owner shown. 15 is the loosest caution setting and comes from the triage sheet | 4 |
| Buying at auction is outside the model | Not the default workflow; not outside the model | 2A, 9.1 |
| List stacking is not the method and has no support | The material conflicts. Do not sum or require; do show facts separately | 6.3 |
| Value floors as fixed numbers | Settings, with whose number each is | 4 |
| A living owner is excluded from curative leads | Death is not a gate. "Require deceased owner" exists and is off by default | 2B, 4 |
| Mortgage foreclosure is only "supporting" | Foreclosure is its own lens with its own lead types | 2, 2A |
| Eleven checkpoints | Ten. The sheet itself misprints eleven | 6.4, 9.1 |
| South Carolina years counted from a January late date | Year rule not applied to SC rows; SC stages pending the owner (1.3). Enforcement delinquency starts 17 March | 1.3, 5.2 |
| NC and SC law marked "confirm" | Filled from the law files with citations; what remains unconfirmed is listed | 5 |
| Occupied by an owner or heir is excluded | A setting: strong caution by default, hide as the stricter option, never excluded from the foreclosure lens | 4 |
| Vacant land ranked as weak | Asset type is never a filter; land with a recorded title or access defect is its own lead type | 2B |
| Landlocked scrubbed | Caution label and access field | 4 |
| Podcasts treated as secondary | Weight by speaker, not by medium | 0.2 |
| Personal names of partners and staff used | Role labels only | 0.2 |
| One blended view of "distress" | Two lenses, never blended | 2 |

---

## 10. Rows added from the course material (2026-12-29)

Every row below is a **PROPOSAL**: the owner has not ruled on it, and it changes no score or tier. "Now" describes the code on 2026-12-29 where it was read; "not audited" otherwise.

### 10.1 Title and debt items

| # | Subject | Proposed rule | Source | Now |
|---|---|---|---|---|
| P1 | Bankruptcy | Record every owner's and heir's filings with filing and discharge dates. Active: caution, and HARD STOP without the trustee's approval. Any past filing: a title item to check before contract, never a reason to drop the row | book ch.11 pp.56-57; triage sheet; a guest operator (compare filing date with inheritance date) | Active stay is checked; heirs' filings are not searched |
| P2 | Lawsuits other than tax suits and foreclosures | A pending suit over the property is a caution labelled "other litigation" in both lenses, with court, case number and date. The person decides; the founder's rule is to stay away | founder (podcast 019) | No general lawsuit field |
| P3 | Divorce | Hold whether the decree itself conveyed the property or only ordered a deed that was never recorded. The second is a chain defect (D8). Decision 1.1(c) on the window is unchanged | guest operator (podcast 026); founder accepts a decree as chain evidence case by case | Not held |
| P4 | Code and city liens | Mark the lien picture "incomplete: no municipal check" until the city or county was asked. Code, mowing, demolition and utility liens are often not in the county index. Never require them (section 6.3) | guest operator (podcast 060); founder; partner C | Not marked |
| P5 | Unreleased old mortgages | List them with recording date, maturity date if stated, and the lender's present status. NC: foreclosure barred 10 years after default or last payment (G.S. 1-47(3), 45-21.12); the lien of a recorded instrument expires 15 years after the stated maturity (G.S. 45-36.24, read only in part). SC: the period is **not confirmed** (not in the SC law file). Show "possibly unenforceable", never "released" | founder (podcasts 008, 019); guest operator (060); NC law file | Lien type only |
| P6 | Chain depth | Record how far back the chain was read, in years. The triage sheet's CLEAN is complete and clean back at least 30 years; anything shorter is "chain read back to [year]", never "clean" | triage sheet, checkpoint 6 | Stored transfers only; depth not stated |
| P7 | Tax deed in the chain | CAUTION on checkpoint 6, shown with the deed's date | triage sheet | Not flagged |
| P8 | Probate filed, no order | Keep "application filed, no order or letters" apart from "open and moving". After the county's usual time it reads "stalled", with the filing date | note writers' reading of the course's probate checks; board's own | Not a separate state |
| P9 | Named administrator or executor | When a probate names one, store the name, appointment date, source, and whether still serving and alive. That person is the first contact; a sole administrator or executor may control only the decedent's share | founder and staff (bootcamp) | `raw.probate` and estate notices hold a representative on some rows |
| P10 | Death shown by a recorded affidavit | A recorded affidavit of death or of heirship is **one source**, with book and page. It is not a vital or court record and does not by itself make death "proven dead" (section 3 rule 2) | section 3; sections 5.1 and 5.2 (no statute gives an heirship affidavit effect) | Not read as a source |

### 10.2 List filters (sorting aids, never gates)

The book: within delinquent lists prefer older owners, long ownership, a high delinquent dollar amount and an out-of-state owner (book ch.20 p.108).

| # | Filter | Proposed rule | Now |
|---|---|---|---|
| P11 | Older owner | A label only where an age or birth year comes from an open record with a source. Otherwise "age unknown". Never inferred from a name. SC voter data stays excluded | Not held |
| P12 | Long tenure | Years since the last arm's-length deed, with the deed's date; "unknown" without one | Not held as a field |
| P13 | Out-of-state owner | Mailing state differs from property state, from the tax or parcel record, dated | `distress_stack.out_of_state` |

### 10.3 Freshness limits

The board's own numbers, already in code; no speaker or statute supplies them. Past the limit a fact shows its date and reads "needs re-check".

| # | Fact | Limit | Where |
|---|---|---|---|
| P14 | Tax "still unpaid" check | 30 days | `call_ready.CHECK_MAX_AGE_DAYS` |
| P15 | Sale status | 7 days | `call_ready.STATUS_RECHECK_MAX_DAYS` |
| P16 | Estate notice counted as open | 365 days | `call_ready.ESTATE_NOTICE_MAX_DAYS` |
| P17 | Street imagery used for occupancy | 12 months (section 3 rule 7) | by hand |

### 10.4 Manufactured homes: is it part of the land?

A manufactured home may be titled with the motor-vehicle agency, apart from the land. A deed then does not convey it. Before contract: read the county's tax listing (real or personal property), the home's title status and any recorded affidavit. Read on 2026-12-29 from the official statute pages; **not yet in `docs/law/`** and not a title opinion.

| State | It is part of the land when | If not | Citation |
|---|---|---|---|
| NC | Residential structure; hitch, wheels and axles removed; permanent foundation on land its owner owns, or leases for a primary term of 20 years or more (for property tax). For title: the certificate is surrendered to DMV and the affidavit recorded with the register of deeds | It is personal property; a lien may be on the title, and the home needs its own signature and title transfer | G.S. 105-273(13); 20-109.2; 47-20.6 |
| SC | Wheels, axles and hitch removed and the affidavit for retirement of the title certificate filed with the register of deeds or clerk of court; the DMV then retires the title (lien release or consent and a paid tax receipt required) | The title stays with the DMV and must be handled apart from the deed (reading of the article, not a quoted rule) | S.C. Code 56-19-510 to -560 |

Field: `manufactured home: none / part of the land / separately titled / unknown`. Default unknown. Caution when unknown on a row whose kind or records show a manufactured home.

### 10.5 Value wording

The board's "as-is value" is almost always the county's market value (some rows tax-assessed), not comparable sales. Wherever it is shown it reads **"county value, not checked by a person"** (or the stored basis). It is never called fair market value, and the equity band still derived from an after-repair estimate is not as-is equity.

### 10.6 Where the person's record fields live

Grade with written reason, revisit date, occupancy, willingness to sell, probate status, contact log and do-not-contact are in a private file (`data/lead_records.json`, `foreclosure_scraper/lead_records.py`), keyed on the board's row key (refused for a source-link key or a key shared by different properties; do-not-contact is held per person and per number, on every lead), default "unknown". They are never published. `scripts/lead_view.py` shows them with the 15-second view (setting 23) and the state-law table (`state_law.load_state_law`, read from section 5).

