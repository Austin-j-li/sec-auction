# SEC auction decisions

## Current decisions

12 December 2026 · [Instruction v2.1](../../SEC_Deal_Ledger_Extraction_Instruction.md) · `ledger-json-v2` · [Current files](#current-files)

The filing governs facts. For Alex’s method, use later meetings first, then his [August voice notes](../../ref/alex_voice_notes_2026-08.docx).
Keep compatible details from the [workbook](../../ref/deal_details_Alex_2026.xlsx) and [written instructions](../../ref/CollectionInstructions_Alex_2026.pdf).
Paragraph numbers refer to the voice notes. Row numbers refer to the workbook.

This section identifies the rulings in force. Dates and item numbers refer to the [historical record](#historical-record).
The guide gives the general extraction rules. Keep this record and the reference files outside the blind first pass.

### Alex’s method and joint decisions

- Assess commitment at each bid. An indication with the relevant documents can be formal before the final round.
  A later confirmation at the same price can change commitment. Keep material conditions with the bid (¶¶19, 30, 46–49, 101, 125).
- After the August notes, Austin and Alex retained five fields alongside overall Conditions (1 December, item 1).
  These cover due diligence, financing, regulatory risk, antitrust and exclusivity.
- Separate non-submitters with no stated reason from bidders the target cuts (PetSmart ¶60, Providence & Worcester rows 6030–31).
  Preserve a valuation at the earlier offer separately from a valuation below it (Imprivata rows 6097 and 6100).
- Review round boundaries, board and committee actions, extensions, bidder types, NDA totals, exits, commitment, order, duplicates, scope and units (¶¶169–187).
  The cockpit supports questions and proposed edits. A human decides and signs off.

### Austin’s rulings

- **Entry and competition.** Count a bidder once per spell. Contact alone gives no entry or exit. Distinguish stage admissions from live bidders.
  Mac-Gray has four live bidders by July 24. Providence has 25 NDA signers and nine initial offers.
  That leaves 16 non-submitters. The target then cuts two of the nine, leaving seven (12 October, items 2–3, and 11 December, items 1 and 3).
- **Processes and rounds.** Apply the break, lapse and fresh-step criteria together. A restart of outreach after exclusivity can open a round within the same process.
  The September questions on this point are closed. A further request inside an announced final round continues it (27 September evening, 28 September, item 2, and 12 December, item 2).
- **Deadlines.** A same-round request to improve bids by a later date before decisive action extends the request.
  A new round has its own due date. Feedback without a due date or offer form sets no deadline (14 October, items 4–5).
  Passage without action counts as an extension. An unclear outcome stays missing (9 December, item 4).
- **Continuity.** A considered late response can preserve a spell. Kraton J stays active until the July 20 target cut.
  This replaces both September exit dates and the July 19 re-entry (10 December, item 4).
  A stage exclusion or executed rival exclusivity locks the bidder out. Attribute a later report of stopping to that lockout once (11 December, item 2).
  An ignored unsolicited bid cannot undo a lockout.
- **Exit actor.** A refusal to raise a standing offer leaves it live until withdrawal or exclusion (10 December, ruling 4.2).
  Imprivata Sponsor B withdrew on June 29 with a valuation below the earlier bid (9 October, item 5).
  C1 counts bidder exits as dropouts. C2 censors only inferred bidder exits. Neither counts a target exclusion as a bidder exit (9 December, item 5).
- **Commitment.** Judge the offer at communication. Keep confirmatory diligence separate from broader incomplete work (12 October, item 1).
  The invitation matters for the announced final round, as Penford A illustrates. A separate early markup does not confer formality.
  Qualifying documents remain effective until withdrawal or replacement. A first revised draft in definitive negotiation can confirm a standing offer (27 September, F1–F3, and 10 December, ruling 4.4).
- **Conditions.** A formal offer can receive None when diligence or financing is silent. This convention does not prove completion.
  Required exclusivity or regulatory risk, including antitrust risk, alone makes an otherwise clean formal offer Light.
  Neither alone removes formal status. This settles the September F8 deferral (9 December, item 7).
  Explicit funding shortfalls override a waiver. Draft debt letters alone do not (2 December, item 3, and 10 December, ruling 4.3).
- **Estimation.** T1 starts from T0 and removes formal status for a financing contingency, at least two weeks of substantive diligence or a material right to reprice or withdraw.
  T1_T2 also excludes ranges and one-sided prices from formal status. A missing price alone does not downgrade a bid.
  Keep upfront and contingent value separate. Count the first formal upgrade at a standing price once per reading.
  A return to an older price after an intervening price is a revision (9 October, item 2, and 9 December, items 3, 6 and 8).

### Project conventions and implementation

- Reconstruct live counts after each event, including the focal bidder. Later evidence can clarify earlier membership.
  Transfer a subset from its source groups once. Keep an unknown type split unknown. A group price range gives extrema, not individual offers.
- An exact residual can prove attrition without a stated motive. Preserve its inferred status.
  For comparison only, Alex’s generic `Drop` can match either bidder-side exit label. It cannot match a target exclusion.
- The event order governs same-day actions. Sort dates organize evidence only. Preserve date bounds for responses that span a deadline.
  Match each request to its own recipients. Unknown recipients imply no automatic non-submission.
- Apply the auction screen and whole-company bid requirement separately to each process. A failed attempt can qualify.
  Do not assign the eventual buyer or terms to an earlier attempt. Zep illustrates this distinction.
- Keep T0, T1u, T2, T3 and T1_fin_persist available alongside T1 and T1_T2. The store manifest explains the readings.
  A condition-only amendment preserves the standing offer. Reassess conditions on a confirmation. Keep simultaneous alternatives distinct.
- The [schema generator](../tools/ledger/spec.py) defines the current JSON fields. It replaces earlier field lists and workbook layouts.
  New extractions default to `gpt-6.3-astra` through Codex. This replaces the 10 December model default. Preserve historical labels.
  Match the exact guide, schema, filing and run result. A version label alone cannot verify compatibility.
  Keep pending, failed and unverified work out of research releases. Excel is an audit projection.

## Historical record

The text below records earlier decisions in date order. Keep it for provenance.
Past plans, open questions, approval states, commands and folder names describe their dates only.
Some files, including the former `evidence/` folder, are absent from this checkout.
Use the [current decisions](#current-decisions) above for superseded points and [AGENTS.md](../../AGENTS.md) for project procedures.

<details>
<summary>September to December 2026, through the v2.0 trim</summary>

Started 27 September 2026. Austin and Claude go through every difference between the v0 instruction and Alex's conventions, one theme at a time, and record Austin's decision here as it is made. This file is the record; the chat is not.

Evidence is in `evidence/`: four Opus 5.5 lane audits (`lane_A–D.md`), the merged list of 41 themes (`merged.md`), the GPT-6 Astra review (`astra_review.md`), Claude's reconciliation (`ADOPT_NEXT.md`), and numbered text of Alex's voice notes and collection instructions.

A decision is one of:
- **Adopt**: the approved wording goes into the next general amendment.
- **Adopt, confirm with Alex**: goes in provisionally; the linked question goes to Alex.
- **Ask Alex**: no change until he answers; the question is recorded.
- **Defer**: tooling or estimation, not the instruction.
- **Reject**: no change.

Nothing here changes the instruction by itself. When the sprint ends, the adopted wording becomes one general amendment with a decision-to-clause map, the checker changes that go with it, and a mechanical check. Austin approves that amendment separately. No extraction runs without his command.

## Working rule (from 2026-09-27)

Where Alex has spoken, adopt his view. His later voice notes override his earlier collection instructions and hand-coded workbook; where the voice notes are silent, the collection instructions and workbook give his view; the filing governs facts (Austin, 27 Sep evening). Where he is silent in all three, use the simplest wording. Where he contradicts the filing or himself, Austin judges on his behalf or asks him. **Austin's earlier rulings are overturned where they contradict Alex** (Austin, 2026-09-27). Checked: only the same-offer rule contradicted Alex (V¶30), and F2 overturns it; the other settled rulings agree with Alex (V¶22, V¶41, V¶45, V¶95–97, V¶184, CI p.7) or he is silent on them. That check covered STATUS's settled list only. The VM's 25–26 September rulings (V114_SPEC, V1141_SPEC, root HANDOFF, on branch `vm-live-2026-09-26`) are also overturned where these decisions differ; `vm_check/lane_C_decisions.md` lists them (C1–C18). Austin's attention goes to what the research depends on: round counts, who is live at each stage, and formal versus informal bids. After the amendment, re-extract the nine deals (on Austin's command) and compare with Alex's hand coding; let disagreements show which details matter.

## Order of work

1. **Round map:** R1, R2, R3, R6, R7, R9, R5. After these, check the resulting round map on all nine deals.
2. **Exits and participants:** P3, P1, P2, P4, P6, P8, P9, P10, P11, P7.
3. **Bids and conditions:** F6, F9, F10, F11, F12, F7, F4, F5, F1, F2, F3, F8.
4. **Output and review:** O3, O4, O8, O9, O6, O1, O7, O5, O2.
5. **Conventions for Alex:** R4, R8, P5, and the final questionnaire.
6. **Amendment:** draft text, decision-to-clause map, checker changes, mechanical check.

## Decisions

| Theme | Title | Proposed | Decision | Date | Notes |
|---|---|---|---|---|---|
| R1 | Request to some but not all eligible parties opens a round | Adopt | **Adopt** | 2026-09-27 | As drafted |
| R2 | Round opens at the decision on who advances | Adopt | **Adopt** | 2026-09-27 | As drafted; Datalink awaited parties to Alex (Q2) |
| R3 | Trigger (d): pause or lapsed exclusivity | Adopt guard; rest to Alex | **Adopt guard; keep v0 triggers (Austin for Alex)** | 2026-09-27 | Restart after exclusivity lapses is a new round |
| R4 | Finality: label or substance; informal final round | Ask Alex | **Adopt (Austin for Alex): substance over label; bids in negotiation Formal** | 2026-09-27 | Off the Alex list |
| R5 | When round 1 starts | Adopt, confirm with Alex | **Adopt (Alex V¶71, V¶173); plus V¶55 meeting rule (PetSmart Oct 3)** | 2026-09-27 | Decision 1 batch; Q8 decided |
| R6 | Rounds only for the whole company | Adopt | **Adopt** | 2026-09-27 | Applies the settled partial rule (E1) to round rules; not a reopening |
| R7 | Round dating and ordering details | Adopt | **Adopt (Alex's view)** | 2026-09-27 | (a) V¶25, (c) CI p.8; (b) Alex silent, simplest option; round-1 dating moved to R5 |
| R8 | Process gap measurement | Ask Alex | **Adopt (Austin for Alex): measure from last dated contact** | 2026-09-27 | sTec 2 processes (V¶118) |
| R9 | "Enforced" means decisive action | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| F1 | When documents make a bid Formal | Ask Alex | **Adopt (Austin for Alex): markup must come with the bid** | 2026-09-27 | Reproduces V¶74 |
| F2 | Late markup without a price | Ask Alex | **Adopt (Austin for Alex): confirmation by documents copies the latest price** | 2026-09-27 | Amends the settled same-offer rule; accepts Penford Oct 8 |
| F3 | Price-only revision after a Formal bid | Ask Alex | **Adopt (Austin for Alex): Formality persists while markup on table** | 2026-09-27 | |
| F4 | Diligence bundled with exclusivity is Heavy | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| F5 | "None stated" against Unclear | Ask Alex | **Adopt (Austin for Alex): silence is None for Formal bids; required exclusivity at least Light** | 2026-09-27 | V¶125, V¶183, V¶19, V¶49 |
| F6 | "No firm commitment" means Contingent | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| F7 | Legal bargaining against conditions on proceeding | Adopt | **Adopt (Alex silent; simplest)** | 2026-09-27 | Decision 1 batch |
| F8 | Regulatory risk and Heavy | Defer | **Defer** | 2026-09-27 | Decision 1 batch |
| F9 | Commitment letter alone is not Formal | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| F10 | Contingent payment with no stated date | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| F11 | Later "indication" label | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| F12 | Target's preference between alternatives | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P1 | Named party inside an unnamed group | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P2 | Re-contacted parties double counted | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P3 | Inferred stage-opening exit against later withdrawal | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P4 | NDA dating and memoranda | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P5 | Activist and initiation | Ask Alex | **Adopt (Austin for Alex): record activists broadly; influence only if a sale demand comes first; 'mixed' initiation** | 2026-09-27 | V¶119, V¶39, CI p.5 |
| P6 | Type split by exact arithmetic | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P7 | Advisers | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P8 | Date bounds from linked events | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P9 | Bidder names that change | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P10 | Public/private and non-US status | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| P11 | Contact rows for the opening outreach | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| O1 | Mandatory review items | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| O2 | Real-time review | Ask Alex | **Defer (Austin): work through the cockpit for now** | 2026-09-27 | No instruction change |
| O3 | Count and Who on signing and announcements | Adopt | **Adopt (Austin's request)** | 2026-09-27 | Decision 1 batch |
| O4 | Signed acquirer's post-signing revisions | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| O5 | Price normalization inputs | Defer | **Defer** | 2026-09-27 | Decision 1 batch |
| O6 | Pointers to other pages | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| O7 | Filing link | Defer | **Defer** | 2026-09-27 | Decision 1 batch |
| O8 | Go-shop definition | Adopt | **Adopt** | 2026-09-27 | Decision 1 batch |
| O9 | Rounds counts against the ledger | Adopt | **Adopt (Alex silent; simplest)** | 2026-09-27 | Decision 1 batch |

## Questions for Alex (built up as decisions are made)

None open. Every item was decided by Austin on Alex's behalf or resolved from Alex's notes.

Decided by Austin for Alex (off the list): finality (R4); process gap (R8); conditions (F5); initiation and activists (P5); PetSmart round-1 date (Q8, Alex's Oct 3); real-time review deferred to the cockpit (O2); negotiation-stage formality; F1–F3; Datalink parties "still considering" (dropped under the settled rule, CI p.7; Re-entered if they return); restart after exclusivity lapses is a new round (R3).

Resolved from Alex's own notes: Kraton Party J on July 6 is dropped (V¶82: "out of 10 NDA agreements, only 4 bidders ... will continue"), Re-entered at its July 19 bid, dropped again on July 20. *Superseded by ruling 1 of 28 September: J Did not submit June 29, Re-entered by July 19 (its indication is dated only “By July 19, 2021”, p.36), dropped July 20.*

Possible slip in Alex's notes (filing fact, not a convention): V¶50 names Mac-Gray Parties B and C as dropped on Sep 24; the filing shows C did not submit on Sep 18 and A and B were dropped at CSC/Pamplona's exclusivity on Sep 24. Follow the filing.

## Decision records

Each decided theme gets a short record here: the approved wording, the deals it changes, and anything Austin added.

### R1 (adopted 2026-09-27)

Replaces E6 (a), l.182:

> (a) after the due date of the current round's offers, or after receiving them, sends a common request for new offers to some but not all of the parties eligible in that round. Eligible parties entered the process and could bid in the round, including those whose only exit is an inferred Did not submit; a party whose withdrawal or exclusion was reported before the request is not eligible. Price feedback or a request to one bidder is not a common request. The request need not set a deadline. Within a round announced as final, further requests to the remaining bidders continue that round.

Sources: V¶82, V¶173; Kraton filing p.35. Effects: Kraton July 6 opens round 2 (ruling met); PetSmart Dec 10 continues the final round (V¶61); Providence mid-June and Mac-Gray Aug 27 open nothing; sTec May 16 opens round 2. Accepted consequence: outside final rounds, an improvement request that leaves out NDA signers who never bid opens a round.

### R2 (adopted 2026-09-27)

Replaces the E6 l.187 sentence "A selection that asks for no offers opens no round; the round opens at the request that follows ((a) or (b))":

> A documented target decision admitting named parties to a next stage (further diligence, management meetings, a later request for offers) opens that stage at the decision, if the stage is carried out. Later access, letters and due dates that carry out that stage do not open it again. A later request that leaves out some of the admitted parties is tested under (a) on its own. If no request for offers follows and the target negotiates definitively with the admitted parties, (c) applies at the decision.

Sources: V¶44, V¶173; Mac-Gray p.33, Kraton p.36, PetSmart Nov 3, Datalink p.29. Effects: Mac-Gray round 2 July 25 (was Aug 27); Kraton round 3 July 20 (was Aug 11), I and J dropped July 20; PetSmart final round Nov 3; Providence round 2 by June 1 (was mid-June); Datalink 3 rounds (was 2).

### R3 (adopted in part 2026-09-27)

Adds to the end of E6 (d), l.185:

> Carrying out a stage already opened is not asking again.

The 30-day pause and end-of-exclusivity triggers stay as in v0 until Alex answers Q2. Effect: Mac-Gray stays at 3 rounds (the Aug 27 letter carries out the July 25 stage). Datalink Oct 1 and Synacor Dec 30 remain new rounds under v0, pending Alex. Alex's V¶109 (Synacor, same process after exclusivity lapse) concerns processes, not rounds. *Superseded by evening ruling 1 (27 September): Synacor's reopened round opens Oct 27, 2020, and Dec 30 continues it.*

### R6 (adopted 2026-09-27)

Applies the settled whole-company rule (E1: partials don't count) to the round and sale-decision rules, which v0 left unrestricted. Not a reopening of the partial ruling.

- E6 l.179: "... asks a set of bidders for offers for the whole company (E1) on common terms."
- E6 l.191: "Round 1 opens at the target's first outreach to two or more prospective buyers of the whole company ..."
- D2 l.85: "Target sale decision: the board decides to explore or pursue a sale of the whole company; keep its qualifications."
- Add to E6: "A partial-sale solicitation opens no whole-company round. Preserve its material procedural facts with the relevant Other-scope rows and in the Account."

Sources: V¶96, CI p.7; Kraton p.32 (late 2020 CST-segment talks would otherwise open round 1 and give four rounds).

### R7 (adopted 2026-09-27, following Alex)

- (a) Unreported round opening (V¶25): E6 l.187 becomes "the Round opened row is Inferred = Y, When 'by [first offer]', Date from the last event of the previous round, Date to and Sort date the first offer (an exception to E8's 'by [day]: Date to only')."
- (b) Late answer (Alex silent; simplest option): add to E6 l.191 "A response to an earlier round's solicitation that arrives after the next round has opened carries the round open when it arrives. The Note says which solicitation it answers." Kraton J July 19 = round 2.
- (c) Same-day order (CI p.8): add to E8 "On the day a round opens, the Round opened row comes before the exits it causes; those exits keep the round being left."
- Round-1 dating when the outreach is undated moves to R5.

### Decision 1 batch (adopted 2026-09-27)

Adopted as one batch under the working rule. Wording to carry into the amendment:

- **R5** (V¶71, V¶173). Replace the "where buyers came to the target …" clause of E6 l.191: "Round 1 opens when the target or its banker first contacts two or more prospective buyers of the whole company, dated at the board decision that launched it if the outreach followed within a week or is undated but reported as following it. Where the target never contacts buyers beyond a party that approached it or one it sounded out, round 1 opens at the first NDA or price negotiation the target holds with a whole-company bidder." Penford's Aug 10 $18 becomes round 0. PetSmart's Oct 3 anchor (V¶55) rests on a premise the filing contradicts: Q8.
- **R9** (V¶122–124). E9 items 3–4: "Enforced: after the date, and on the bids in hand, the target selected or excluded bidders, opened the next stage, or chose a bidder for negotiation or exclusivity. Passed without action: bidding continued with no such decision; board review or price feedback alone falls here." D3 How it ended: "For Extended (late bid accepted), give the date of the last late response accepted." Outcome values stay the fixed list.
- **F4** (V¶19). H2: "the filing ties a period of two weeks or more to remaining diligence, alone or together with negotiation or exclusivity, and does not call that diligence confirmatory. Exclusivity or negotiation alone is not a diligence requirement." Example 4 ends "Conditions Heavy; Note 'H2: 45 days' exclusivity for diligence and negotiation'."
- **F6** (V¶47). Financing: "Where the filing says the bid lacks a firm or committed financing arrangement, Financing is Contingent, whatever sources it names."
- **F9** (V¶47). Route 1 drops "a commitment letter": "... a markup or its own draft of the merger agreement or of a voting agreement. A financing commitment letter alone does not make a bid Formal."
- **F10** (V¶84). E13 replaces "A price that depends on criteria is a CVR/earnout only if the extra amount is paid after closing; otherwise it is a range" with: "A separately identified contingent extra payment is a CVR/earnout, recorded apart from the stated upfront price, including when its payment date is unstated. An expressly upfront price adjustment or alternative upfront price is a range. Do not discard a stated base price because the contingent amount is unquantified."
- **F11** (V¶68). E10 Valuation remarks adds: "A retrospective label alone does not turn interest or a market-price reference into a proposal; judge from the passages that report the communication's terms and quote any later label in the Note."
- **F12** (V¶102). E10 adds: "Where the filing reports the target's preference between alternatives, the Note of each alternative row says so."
- **F7** (Alex silent). E10 Conditions on proceeding: "... is a Bid row coded H3 (E12), with the price blank unless restated, wherever the statement appears, including in draft negotiations. Routine drafting and bargaining over legal terms do not alone create a Bid row. An adviser's prediction of what bidders will require is not a bidder's statement." sTec June 20 stays H3 and becomes a Review item. *Superseded in part: the Review item lapsed, since no Review-item category covers this row and none was added for one deal (BUILD_REVIEW M1); the row stays one H3 Bid with no price.*
- **P1** (V¶21–24; settled Providence 16). E3 l.161 replaces "A named party that may belong to the group stays inside it …" with: "For a total of entrants (contacts, confidentiality agreements), a named party the filing includes in the total, or that may belong to it, counts inside it and is not added as another entrant. For a group at a later step (bids received, parties advanced, parties that did not submit), a named party belongs to it only if the filing places it there or exact reported identities and totals uniquely require it. Later silence is not evidence of membership; a named party whose mentions have ended closes under E14."
- **P2** (V¶13, V¶121). E3 adds: "Subtract a previously recorded party from a cohort only where the filing establishes, or exact reconciliation requires, its inclusion in this aggregate; a re-contact or re-sent agreement is not a new entry. The Note gives the total and what was subtracted."
- **P3** (settled sTec Company H). E14 replaces "Record reported exits first." with: "Close each participation at the earliest supported closing event, reported or inferred. Where a bidder not invited into a stage later reports that it will not continue, its exit is at the opening (rule 1); the later report sets Exit reason and is quoted in the Note, with no second exit." Rule 1 adds: "The Note says 'not invited' where the filing reports no exclusion, and 'excluded' where the target tells the bidder it is out."
- **P4** (V¶12, CI p.6). E7 replaces "If the filing dates only the sending of the agreement or of information, When is 'by [that date]'" with: "An agreement reported as sent but not as signed gets no NDA signed row. Where execution is reported but not dated, the sending date is a lower bound (signing on or after it); information sent under the agreement is an upper bound only where the filing shows signing came first. Sending a memorandum or opening a data room never creates an NDA signed row."
- **P6** (V¶80, V¶148). E3: "split by type where the filing states the split or exact arithmetic from the filing's figures gives it; otherwise an unsplit population of different types is Unknown, and the Note gives any bound ('at least 2 financial')."
- **P7** (V¶29, V¶51, V¶73). D2 Adviser: dated when first shown acting for the target on its sale or strategic review (an earlier engagement goes in the Note); a renamed or acquired bank continuing the engagement stays one adviser (both names in the Note, no Adviser ended); a shareholder's adviser goes in the Note of that shareholder's agreement row, naming the client; an unclear client is a Review item. No compulsory tax-adviser rows.
- **P8** (V¶17, V¶55, V¶180). E8 l.215: "Bound an undated event by any dated event the filing links to it: a step that acts on it bounds it from above; a step it answers or follows bounds it from below; an undated event placed between two dated events is bounded by them. Sort date is for ordering only."
- **P9** (CI p.6). E3: "Keep one Who string per bidder unit. Where the filing later names or renames a party it shows to be the same unit, use the later name throughout and give the earlier one in the Note of its first row. A change in the unit itself follows E4."
- **P10** (CI p.7). E3 Type: "On a bidder's first row, the Note says 'public', 'private' or 'non-US' where the filing states it."
- **P11** (V¶40). D2: "Contact: a first contact made at or after the opening of round 1, including the outreach that opens it (E7)."
- **O1** (V¶169–187). Part F adds uncapped Review items R1, R2 … on the Questions sheet, separate from the five Questions: a possible process or round boundary even where the count was kept; a target meeting at or soon after a due date; a selection, renewed approach or unstated opening that may mark a new round; a Formal bid the filing calls an indication, LOI or non-binding; an adviser with an unclear client; a date, count or identity resting on passages on different pages. Each gives pages, the coding chosen and rows affected, or names a source event the ledger omits; R ids go in Flag. F l.343 becomes "Applying a default is never a Question; it may be a Review item." Tooling: a script builds the rest of the queue from the ledger (Unknown types, qualified counts, inferred or unexplained exits, deadline outcomes, partial-only deals, price basis); checker accepts R ids; Austin switches categories off as Alex allows (V¶187). No seven-day cutoff.
- **O3** (Austin's request). D1 col 20: Count filled on bidder rows; Merger agreement signed: Who is the signing acquirer, Count 1 when it is a whole-company bidder, else blank; required on Process terminated, Process restarted, Bidding group changed; blank on Target sale decision, Activist, Adviser, Adviser ended, Round opened, deadline rows, Go-shop changed and the three announcement rows. D2: Who on Sale process announced and Merger announced is the target; on Bid announced, the bidder. Checker updated to match.
- **O4** (V¶104). E2 last sentence: after signing, record the merger announcement; proposals from others and their process events; each change the signed acquirer offers or agrees to in price, consideration or commitments, including a return to an earlier offer; an amendment changing them; go-shop activity; termination. C step 4 adds a check of the last agreed price against the merger-agreement summary and fairness opinion.
- **O6** (V¶17, V¶170). Part B adds: "Where a row's date, count or bidder identity also rests on a passage on another page, end the Note with 'Also p. N'."
- **O8** (V¶113). E6 adds: "A go-shop is a period after signing in which the merger agreement lets the target solicit competing proposals. Open a round only where the filing reports solicitation under that clause; a clause with no reported solicitation goes in the Note of Merger agreement signed."
- **O9** (V¶13). D3: "Who was in reconciles to admissions to that stage; Bids received to distinct whole-company bidder units in it. Where the ledger and these columns differ, correct whichever misstates the filing, or explain a supported difference in How it ended."
- **Deferred:** O5 (price normalization inputs, market prices at estimation; never join on Sort date), O7 (filing link written by the runner), F8 (regulatory risk and Heavy).

### R4 finality (adopted 2026-09-27, Austin judging for Alex)

Austin: "in the negotiation both parties will spam the word final to make they sound hard to get." Off the Alex questionnaire.

E6 l.195 Finality, and the same test in E6 (b) and E11 route 2:

> **Announced as final**: the target told bidders this was the final, binding or best-and-final stage, or that the next step is signing or exclusive negotiation with one of them. A request the filing describes as for non-binding proposals is not final, whatever it is called; the Note records the label.

Effects: sTec May 16 opens round 2 (Not final), May 29 "best and final" opens round 3 (final): 3 rounds (was 2), matching V¶124–125; WDC May 28 stays Formal by its markup (V¶125). Mac-Gray Sep 11 "final indications" with exclusivity next is final (V¶48). Kraton, Datalink, PetSmart final letters unchanged.

### R4 negotiation-stage formality (adopted 2026-09-27, Austin judging for Alex)

E11 route 3 becomes:

> (3) it is made after the target has begun definitive negotiation with that bidder, including a Bid reaffirmed (E10). A bidder that withdrew and returns starts again: its first bid after re-entry is Formal only by another route.

Source: V¶27 ("only formal bids … are allowed or seriously considered by the target at this stage"). Extends v0's route 3 from reaffirmations to revisions. Almost no change in the nine deals (Providence Aug 12 G&W $25 and Penford Oct 14 Ingredion were already Formal; Penford Party A Oct 14 and sTec WDC Jun 10 stay Informal); matters for phoned-in final price bumps in new deals.

### F1 and F3 (adopted 2026-09-27, Austin judging for Alex)

- **F1.** E11 route 1: "(1) the bid comes with a markup or the bidder's own draft of the merger agreement or a voting agreement: submitted in the same communication as the priced proposal, or in the bidder's response to a target request for both price and documents. Documents exchanged at another time do not make an earlier or later bid Formal." Part B adds: "Formality is judged at the bid's communication; the window applies to the condition columns." Effect: Penford Ingredion's Aug 10, Sep 17 and Oct 2 bids stay Informal despite the Sep 6 buyer draft (V¶71, V¶74).
- **F3.** E11 adds: "A revision that changes only price, consideration or conditions keeps route 1 while the bidder's markup or draft is still on the table (the filing reports no withdrawal or replacement of it)." Replaces "A later revision, including one that changes only the price, is Formal only if it meets a route itself." Effect: Providence G&W Jul 26 $22.15 stays Formal.

### F2 (adopted 2026-09-27, Austin judging for Alex)

Austin chose Alex's reading (V¶30) knowing that it amends the settled same-offer rule ("copy an offer only when the bidder says it stands") and adds Penford Oct 8, against V¶74. **STATUS.md's settled ruling must be updated when the amendment is approved.**

E10 adds, after Same offer:

> **Confirmation by documents.** After the target has begun definitive negotiation with a bidder, a revised markup or draft of the merger agreement that the bidder itself submits, with no new price, is a Bid reaffirmed row for that bidder's latest offer ("Same as #n"), copying its price. Code the condition columns from what the filing reports at that time. Record one such row per bidder at its first such submission, and another only if the filing reports a changed term with a later one. Drafts sent by the target never earn a row.

E10 Same offer begins "When a bidder says its earlier offer stands (…), or confirms it by documents (below), copy that bid row …". E2 "successive drafts" becomes "successive drafts, except a bidder's confirmation by documents (E10)".

Effects: Providence Aug 4 Party B, Bid reaffirmed at $24, Formal, conditions as the filing shows (on-site diligence to Aug 11, so not None). Penford Oct 8 Ingredion, Bid reaffirmed at $19, Formal (Alex dates Ingredion's formal offer Oct 14, V¶74); the Oct 14 phone confirmation is a second reaffirmation. Expect most deals' eventual winners to gain one such row at their first revised draft after negotiation began.

### Stage questions (decided 2026-09-27, Austin judging for Alex)

- **Parties the filing says remained in the process.** Austin: "if they didn't submit a new bid by the deadline, even if the filing said they were still considering, I will treat them as dropped. If they ever turn up later, they get a re-entry. A deadline becomes a joke if we allow them in." No exception to the settled rule (consistent with CI p.7). Datalink's two admitted parties not sent the Aug 16 final letters are Dropped by target at the Aug 16 opening; a later return would be Re-entered.
- **Restart after exclusivity lapses.** A new round; E6 (d) stays as in v0 plus the R3 guard. Datalink: 4 rounds (Oct 1). Synacor: the reopened round opens Oct 27, 2020, not Dec 30 (corrected in the evening rulings below).

### R8 (adopted 2026-09-27, Austin judging for Alex)

E5 (b) adds:

> Measure the gap from the last dated sale contact. Undated follow-ups to that contact, and messages that only end or cancel talks, do not restart the clock. Talks in which the target is buying another company, or merger-of-equals talks outside the contest (E1), are not sale contacts.

The 90-day threshold stays. Effects: sTec Nov 14, 2012 (Company A's bank) to Feb 13, 2013 (Company B) is 91 days, so 2 processes (V¶118). Synacor's Company D talks (target buying D) do not bridge Oct 2019 to Jul 2020, so the processes stay separate (V¶108).

### F5 (adopted 2026-09-27, Austin judging for Alex)

- **Silence.** E12 None adds: "or, for a Formal bid, the filing reports no remaining diligence, financing condition or regulatory concern for it." Informal bids with silence stay Unclear. sTec WDC May 28 (markup, nothing said) becomes None, as Alex reads it (V¶125, V¶183).
- **Exclusivity.** E12 Light adds "or Exclusivity is Required"; None requires Exclusivity not Required. A.3 (l.16) and E12 (l.277) change to: exclusivity never makes a bid Heavy or changes Formality, but a required exclusivity makes it at least Light. Follows V¶19 (exclusivity is a condition) without breaking V¶49 (it must not downgrade a Formal bid).

### P5 (adopted 2026-09-27, Austin judging for Alex)

- D2 Activist: "a shareholder urges the target to sell itself or to explore strategic alternatives. The Note begins 'Demands sale' or 'Sale one option' and quotes the demand."
- D5 Initiation: "activist-influenced only if an Activist row whose Note begins 'Demands sale' precedes the target's first sale step (Target interest, Target sale decision or a target-opened round)"; adds "mixed, where both a target-side first step (Target interest or Target sale decision) and a bidder's own Bid precede round 1; the Note names both with dates."
- Effects: sTec gets a Balch Hill Dec 6 Activist row ("Sale one option") and is not activist-influenced (V¶119). Mac-Gray is mixed: Apr 8 Target interest, Jun 21 Party A bid (V¶39, CI p.5). PetSmart stays activist-influenced. `derive_analysis.py` must read the Note prefix and the new value.

### Q8 PetSmart round 1 (decided 2026-09-27, Austin: Alex's date)

Round 1 opens Oct 3, 2014, as V¶55 says. General wording, added to the R5 clause of E6 l.191 (from V¶55's own general statement):

> Where the outreach itself is undated, round 1 opens at the board meeting on the sale process held immediately before the first confidentiality agreements.

PetSmart: Oct 3 board meeting, NDAs in the first week of October, so round 1 opens Oct 3. Other deals have dated outreach and are unchanged. Note: the filing reports communications with 27 parties between Aug 13 and Oct 3; Austin follows Alex's date.

### O2 (deferred 2026-09-27)

Austin: "ignore this interaction for now, we just work with the cockpit." No instruction change; human checking happens in the cockpit workflow. Revisit when the VM is back.

### Evening rulings (27 September 2026, after the VM check)

Austin approved these after the VM reconciliation (`VM_RECONCILIATION.md`, `vm_check/`), with Alex's sources checked for each.

1. **Synacor's reopened round opens Oct 27, 2020 (E6 (d)).** Company E's exclusivity ended Oct 23; on Oct 27 the special committee asked Canaccord to re-initiate outreach and the CEO contacted Company H the same day. The Dec 30 meeting reviewed "ongoing outreach" and continues the round (R3 guard). Alex: same process, contacts renewed on the expiry of exclusivity (V¶109); his workbook marks no round there. This corrects the Stage-questions line above.
2. **A bidder's own statement of the price it would offer is a Bid, including a ceiling or a range.** Source: Alex's workbook for Penford Party A (voice notes silent): Oct 4 ("any offer would be below $17.50–18.00") Informal 17.50–18.00; Oct 13 (value range reduced to $16–18) Informal 16–18; Oct 14 formal letter at $16, Informal (not invited to the Oct 3 final round; the letter's label doesn't decide); Party A exits Oct 14. F11 still holds for remarks without a price level of the bidder's own (a stock-price citation, V¶68).
3. **Route 2 inside a final round is confirmed:** every bid that a bidder invited to a round announced as final makes during that round (CI p.9, V¶27). A party not invited stays outside route 2 (Penford Party A).
4. **Kept as in v0, from Alex's sources:** Other-scope bid rows keep Formality and Conditions (his workbook labels partial bids Informal/Formal in Meredith and Synacor; V¶150); the process Question stays required for every multi-process deal and every round opened by (d) or inference (V¶110, V¶132); the nine exit reasons stay (his dropout codes fit them; no merge).
5. **Version label:** "Version 1".
6. **Workbook check:** the builder compares the draft's outcomes on the nine deals with Alex's workbook for every theme decided as "Alex silent" or "Austin judging for Alex", and lists disagreements for Austin. It changes nothing by itself.
7. **Build and deployment:** development moves to the VM; the build happens in a fresh VM clone on branch `version-1`, by whichever agent team Austin chooses; the app is rebuilt from the archived VM code (`vm-live-2026-09-26`) and wired to the new tools; the app restarts on a fresh catalog (13 deals and their filings, both accounts' sign-ins kept, old instruction versions and working copies archived, their review judgments carried into the Version 1 review by hand); the switch-over is a later step on Austin's order; the old folders are deleted a week after a clean switch-over. Full plan: `BUILD_SPEC.md`.


### Rulings of 28 September 2026 (after the Version 1 build and its review)

Austin approved these after four independent reviews of the build (`BUILD_REVIEW.md`), with Alex's sources checked for each.

1. **Missed due date.** Replaces the retained V114 D10 sentence (draft E14 l.326), the "missed due date by a bidder that continues" Other material event (D2 l.93) and "Name any bidder that missed a due date but continued" (D3 l.117) with:

   > A bidder asked to bid by a due date that has not bid by then exits at the due date (Did not submit), whatever it says about still considering. Exception: if the target takes its late bid before the next round opens, or admits it to the next round, it never left: there is no exit row, and the deadline row's outcome is Extended (late bid accepted). A bidder that returns after that is Re-entered.

   Austin: a bidder that says it is still considering and does nothing else is dropped; one that bids late and is accepted or advanced marks a deadline extension, as agreed with Alex. One observable test, no judgment about who "continues". Alex: late accepted bids stay in the round and set the effective deadline (V¶17–18); extensions and soft deadlines are recorded, not new rounds (V¶61–63, V¶122–123, V¶143, V¶174); DropTarget and re-entry (CI p.7). Alex never states when a non-submitter's exit is dated (his workbook uses the due date, the next opening or a later report); the due date is the simplest single clock. Effects: accepted late bids (Mac-Gray B/C July 24 and A/C September 10, sTec D May 10) stay live with Extended; Datalink's two parties still drop at August 16. **Kraton J: Did not submit June 29** (replaces the July 6 date resolved from V¶82 above; J is still outside round 2), Re-entered July 19, dropped July 20.
2. **Finality resets after a restart.** A round opened by (d) after exclusivity lapses starts the finality test afresh: (c)'s "with no final round yet" looks only at rounds since that restart. Effect: Synacor process 3 gains round 4 at January 6, 2021 (CLP selected for definitive negotiation; inferred final; the January 7 LOI carries it), so 4 rounds in process 3 (was 3). October 27 and December 30 unchanged.
3. **Financing: F6 wins.** Where the filing says a bid lacks firm or committed financing, Financing is Contingent even if the bid is stated not to be subject to a financing condition. Remove the draft's precedence clause (E12 l.288; reconciliation 16, from V114 D5). F6 as ruled; Alex V¶47.
4. **Round 1 date for loosely dated or undated outreach (no ranges).** Outreach dated only to a period counts from the period's start, so a period starting within a week of the launch decision dates round 1 at the decision (keeps Providence "week of March 28" and Kraton "end of May" at their anchors). Truly undated outreach: the board meeting on the sale process held immediately before the first confidentiality agreements; if there is none, the latest dated event the filing places before the outreach (such as the banker's engagement or the board's direction). Effects: Penford August 28, 2014 (was September 1–9); Synacor P1 May 8, 2018, P2 August 25, 2019, P3 July 13, 2020 (were bounded ranges).
5. **Ruling 1 refined; E9 unchanged (Austin, after the fix pass).** The exception also covers a bidder the target admits to the next round or gives more time, with or without a late bid; a new date it is given becomes its due date. Effect: sTec D, which never bid by May 28 or May 30 but was asked for a best-and-final proposal on May 29 and told on May 31 it "had an opportunity to continue in the process", stays live and Withdrew June 5 (Alex's June 5 drop agrees). E9 is left as drafted: a late required response the target considers counts toward Extended (late bid accepted) even after the next round has opened, while on the ledger that bid is a re-entry (Kraton June 29: Extended, last late response J's July 19). To avoid duplication the draft states the rule once, as E14 closing event 3; the due date's outcome lives only in E9 and re-entry only in the Re-entered rule.
6. **Late bids, more time and "Extended" defined (Austin, after the re-review; VERSION1_REREVIEW.md §1).**
   - (a) E9's Extended means a later due date for the same request, set before the target acted on the bids in hand; a new round's due date is not an extension.
   - (b) One verb for late bids and re-entry, used in E9, E14 closing event 3 and the Re-entered rule: the target *considers* a bid when it replies to the bidder about it or its board discusses that offer; a briefing on communications is not enough.
   - (c) The target *gives more time* when it asks or allows the bidder to bid after the due date, before the next round opens. Effects: sTec D live until it Withdrew June 5; Synacor H, encouraged on September 22 to submit a proposal, is live until the September 23 exclusivity (Dropped by target).
7. **Not invited, then asked (Austin, following Alex).** A bidder not invited into a stage when it opens, whom the target asks for an offer before that stage ends, never left: no exit at the opening and no Re-entered row. Its bids keep their own Formality (a bidder never invited into a round announced as final is not route 2). Source: Alex V¶72 (Penford: the October 3 decision is "not explicitly excluding other bidders") and his workbook (Party A continuous from its September 30 NDA to one Drop on October 14; no October 3 exit). Same principle as rulings 5 and 6: the target's own action decides. Effect: Penford Party A live September 30 to October 14 (Informal bids October 3–4, 13 and 14; Not selected at signing October 14). Other deals to be checked for spillover before adoption is final.

*Record corrections (28 September, re-review fix pass): sTec D gave a verbal indication above $5.60 on April 23, after the process letter, so the May 3 outcome is Enforced, not Extended (late bid accepted) at May 10 as ruling 1's effects said; D stays live either way. Ruling 7's spillover check found one further case, Providence D and E (see VERSION1_REREVIEW follow-up), pending Austin.*
8. **Ruling 7 limited (Austin).** Ruling 7 covers a bidder not invited into a stage, not one the target told it was out. Alex draws this line himself: Penford's October 3 decision was "not explicitly excluding other bidders" (V¶72), so Party A stays continuous; at Providence GHF told "the remaining bidders", D and E included, that they were "no longer involved in the process", and his workbook drops them July 27 and marks their August 1 bids "Reengaged". With the limit, ruling 7 changes only Penford Party A in the nine deals.
9. **Overfitting audit (Austin, after the single-case audit of 70bf602).** Apply the audit's cuts that reverse no ruling (about 220 words: flagged items with at most one case whose deletion or folding changes no coding in the nine deals beyond a Note or one date bound); keep one sentence defining an invitation to a returning bidder. F12 and P7 stay (Alex asked for them) with trimmed wording. Ruling 2 applies to Datalink as well: after the October 1 reopening, the October 26 move to exclusivity with Insight opens an inferred final round 5 (5 rounds, not 4), the same pattern as Synacor January 6. For the evaluation, report agreement on codings produced by single-deal rules (Synacor round 4, Penford A, PetSmart October 3, sTec rounds and processes, WDC June 10, Datalink August 16 and round 5, Meredith scope, Penford July 17, Kraton J) separately from the rest; only a held-out test measures generalization.

### Ruling of 8 October 2026 (after the voice-doc review)

Austin approved this after the review of Version 1 and its tools against Alex's voice notes.

1. **"Mixed" Initiation needs the target to move first.** D5 now reads: "Otherwise **mixed** where a target-side first step (Target interest or Target sale decision) comes before every Bidder interest and Bid row and a bidder's own Bid follows it, all before round 1". P5 (27 September) adopted "mixed" from Alex's Mac-Gray note but set no order, so a deal where a bidder bid first and the board then decided to sell also read "mixed". Alex: at Mac-Gray "the target has made the first move" and Party A bid later, "a bit of both" (V¶38–39, CI p.5); at Penford, Ingredion approached the target first, which is bidder interest (V¶68). Effects on the 13 Version 1 workbooks of 28 September: Penford (Ingredion Bidder interest July 17), Datalink (Party A Bid January 19) and Imprivata (Thoma Bravo Bidder interest January 1) become bidder-led; Pepco's recorded bidder-led now agrees with the rule; Mac-Gray stays mixed. `derive_analysis.py` applies the order test, so `review_list.py` flags the three recorded "mixed" values for review.

### Rulings of 9 October 2026 (after the GPT project review)

Austin decided these in the project thread after Claude's check of the GPT review (`_dev/reviews/2026-10-09/`).

1. **A time limit on an offer is not H3.** E12 H3 now reads: "A CVR/earnout, the bidder's own internal approvals and a time limit on the offer (an expiry, or a demand to sign or announce by a date) never trigger H3; give a time limit in the Note." Before, the 13 Version 1 workbooks of 28 September disagreed: Synacor #61 (the winning raise had to be signed that day) was Heavy, and Providence & Worcester #60 (an offer with an expiry) had no H3. Effect: Synacor #61's Conditions become None, with the time limit in the Note; Providence & Worcester #60 already agrees.
2. **A return to an older price is a revision, not a Same offer.** E10 Revisions already listed "a return to an older price" as a new Bid row, and Same offer did not exclude it. Same offer now ends: "A Same-offer row copies the bidder's latest stated offer; a return to an older price is a revision (Revisions above), not a Same offer." Effect: Providence & Worcester #52 (Party E's return to $21.26 after its $23.81 at #50, recorded "Same as #33") becomes a Bid row with its own price. The checker's `ledger.same_as_after_revision` warning (PR #9) flags rows of this kind.
3. **Kraton Parent financing is Committed.** Under E12 Financing, a bid stated not to be subject to a financing condition is Committed, and the Contingent override applies only where the filing says the bid lacks a firm or committed arrangement. Parent's 8 September markup said financing "would not be a condition"; nothing later says financing was not firm, and the Debt Commitment Letter was signed on 27 September. Effect: Kraton #49 becomes Committed; #41 stays Committed and #43 stays Not stated. No instruction change.
4. **Meredith is dropped from the project.** Its filing, its catalog and manifest entries and its seed row are removed (`make_seed.py` keeps it out of a rebuilt seed), and `DESCRIPTIVE_ONLY` in `derive_analysis.py` is empty. This supersedes the Meredith scope rulings and its place in ruling 9's single-deal list. The dated records (this log, the reviews, Alex's voice notes and workbook) keep what they say. In the live cockpit, Meredith leaves the deal list at the next release; its rows stay in the database and the backups.
5. **Imprivata Sponsor B withdrew on 29 June, as Alex coded it.** On 29 June 2016, Sponsor B said that a final bid, "if it were to submit" one, would be "significantly below" its 9 June range of $17–18. Barclays said the committee would not be interested, and there were no further talks. Alex's workbook codes Sponsor B on 2016-06-29 as "DropBelowInf", which `compare_alex.py` reads as Withdrew, reason "Value below earlier offer". The 28 September ledger has an Other material event on 06/29 (#33; first recorded as #34, corrected 12 October) and Did not submit on 07/08 (#40). Effect: one Withdrew row on 06/29, Exit reason "Value below earlier offer", with the statement quoted in the Note; #40 goes. This is a reading of this filing under E14 Withdrew, not an instruction change; report agreement on it separately, like ruling 9's single-deal codings.

### Rulings of 12 October 2026 (after the panel check of GPT's 12 October review)

Austin approved these in the project thread after a panel (Fable, Opus and Sonnet) checked GPT's review of Version 1 claim by claim. Each one takes the panel's recommendation.

1. **The condition columns describe the bid at its communication.** Part B now reads: "The condition columns describe the bid's conditions as they stood at its communication. What the filing says from the communication up to that bidder's next bid, Exclusivity changed row, process-only request (E10), exit or signing row is evidence of that state; forecasts count. A change inside that window, such as diligence completed or financing committed after the bid, does not change the row; give it in the Note." The first sentence of E12 agrees. Before, the window rule did not say which state wins when both appear in the window; ALEX_ALIGNMENT §9 left this open. Effect: Datalink #76 (Insight, 11/02/2016, $11.25) keeps Due diligence Incomplete, and its Note keeps the 11/02–11/06 completion. The #76 item of the 8 October to-do list is dropped. No other bid row of the 12 workbooks codes a later completion or commitment.
2. **"Who was in" counts admitted bidders.** D3 column 5 now reads: "the bidders admitted to the stage, including those that enter during it: number, by type, with names. Leave out parties contacted that never enter; How opened may give the outreach." The reconciliation sentence agrees. Before, column 5 said "invited" and the reconciliation said "admissions". `derive_analysis.py` compares the cell with the bidders the ledger admits to the round or enters in it (`admitted_hi` in rounds.csv), not with the most bidders present at one time. Synacor process 3 round 3 (Company E, then CLP) therefore no longer warns. Effect: six Rounds cells lead with a contact count, and the review should give the admitted count: Imprivata round 1 (15 contacted; the ledger admits 7), Mac-Gray round 1 (50; 20), Zep process 2 round 1 (50; 25), Zep process 3 round 3 (58; 0), sTec process 2 round 1 (18; 6) and Penford round 1 (7; 4). Pepco round 1 (8; 5) waits for its open question Q1.
3. **Upper competitor counts follow E3.** E3 counts a party that may belong to an earlier total inside that total. `derive_analysis.py` applied this only to `live_point`; `live_hi` also let such a party be a new entrant. Now every bound counts it inside the cohort, and the manifest names each such row. `live_lo` and `live_point` do not change. A party whose own contact row follows the cohort entries is still a new entrant. Effect: PetSmart after the 11/03 selection is 4–4 (was 4–6); Datalink after the 07/27 selection is 5–5 (was 5–11); Providence ends at 0–0 (was 0–4).
4. **T2 tests ranges, not missing prices.** Alex's rule makes a bid expressed as a range Informal (CI p.7). T2 now removes Formal only from a bid whose upfront price is a range, a one-sided bound or an invalid cell. A bid with no stated price keeps T0. Before, T2 also removed 15 Formal bids that state no price. Effect: T2 gives 66 Formal of 154 bid rows (was 51).
5. **PetSmart's November diligence is H2.** "During November, the bidders engaged in further extensive due diligence investigations of the Company" ties a period of two weeks or more to remaining diligence for the 30 October indications of the four finalists, because November lies inside each one's window. This is a reading of this filing under the present H2, not an instruction change. Effect: #18 and #25 stay Heavy. #19 and #20 (the two financial bidders that later formed Bidder 3, with the same window) become Due diligence Incomplete and Conditions Heavy at review. #21 (its window ends at #25) and #22 (eliminated 3 November) do not change.
6. **Zep #39 is Unclear, not Light.** The window of the 03/13/2015 bid ends at #40, the 03/15 Exclusivity changed row (Part B). New Mountain Capital's 03/15 statement that it "would accelerate its due diligence process" therefore cannot make #39 Light. On 03/13 it said only that it would "work expeditiously towards the signing". The diligence meetings "throughout March 2015" mostly fall after 03/15, outside the window, so they give no H2. Effect: #39 Conditions Unclear at review (T1u loses one Formal row).

*Tool fixes with no research choice (same pull request): a Process terminated or Process restarted row now exports the change that takes the closed process to zero, carries the process it closes, and leaves the count blank when the ledger's Count is blank, so each process's exported changes add up to its live counts; participation.csv and other_scope.csv carry the row's Flag; other_scope.csv carries Date from and Date to; questions.csv exports the Questions sheet; the manifest records the git commit and the hashes of `derive_analysis.py` and `check_lean.py`.*

### Rulings of 14 October 2026 (after the instruction panel)

Austin asked a Fable and Opus panel (both xhigh) to scan the extractions for instruction text that needs polish or streamlining. Claude checked each proposal against the filings, these rulings and ROUND_MAP, and Austin approved the result in the project thread. Each change states a general rule; none rests on one reviewed deal. The panel reports and the verdict are in the project files (`reviews/manual-ranking/instruction-panel/`). Instruction SHA-256 `d85324fa…0fff834`; the line count is unchanged.

1. **A remark with no figure is not a Bid (E10).** "A remark with no figure of its own, that a bid, if made, would be below or not meaningfully above the bidder's earlier offer, is not a ceiling and not a Bid. Where the bidder then stops, the remark is the evidence for its exit and Exit reason (E14), quoted in the Note." The last sentence now reads "otherwise an Other material event". Source: evening ruling 2 of 27 September ("F11 still holds for remarks without a price level of the bidder's own") and ruling 5 of 9 October (Imprivata Sponsor B Withdrew 06/29). Evidence: 3 of 6 Imprivata runs (Astra, Sol, Opus high blind run #28 and #34) coded these remarks as unpriced Bids.
2. **Projections no bidder receives earn no row (E2).** "Projections that no bidder asks for or receives, such as an update for the board or the financial adviser, earn no row." Evidence: Penford, Sol #17 and #43.
3. **The Questions word limit counts the whole entry (D4).** "Each entry is at most 60 words across all its cells". This is how `check_lean.py` already counts; every Opus run read the limit per cell.
4. **A partial request does not carry out a stage; price feedback is not a request (E6).** After round 1: "A request that leaves out some of them does not carry out the stage and is tested under (a) on its own." (a): "Price feedback is not a request for offers here or under After round 1. A request to improve a price, with no due date or form of offer, is price feedback." Source: the R2 text and CHANGE_MAP S4 ("tested under (a)"), compressed out of v1.1; Austin's 14 October call that Imprivata has two rounds. Evidence: Datalink 08/16 (Opus high blind run and the V1 reference), Imprivata round 3 (Sol, Astra).
5. **Extended covers a same-round request to improve (E9).** "A request in the same round to improve bids by a later date sets such a due date; a new round's due date is not an extension." Austin chose this direction over Passed without action. It agrees with ROUND_MAP (PetSmart 12/10 → 12/12) and Alex V¶61–63. Effect: Medivation 08/19 is Extended under the two-round reading.
6. **The undo rule covers cohorts (E14).** Events 3 and 4: "For a cohort, only the members the target admits or asks never left; the Did not submit row holds the rest, with its Count basis in the Note." Source: ruling 1 of 28 September ("admits it to the next round, it never left"). Evidence: Medivation 08/10 (Sol, Astra counted the invitees twice).
7. **A never-left bidder's round (E14).** "Its later rows carry the round open at that action." Austin chose the narrowed form: Who was in still counts admitted bidders only (12 October ruling 2; Alex V¶72 puts only Ingredion in Penford's round two). Agrees with ROUND_MAP and Alex's row order (Penford Party A after the 10/03 marker; Imprivata Strategic 3 after the 06/12 marker). No V1 cell changes.
8. **Streamlining.** E10's definition of definitive negotiation no longer points back to trigger (c), which points to it. E3's subtraction sentence repeated the later-step test and the cohort Count rule, so it is cut to "The cohort's Note gives the total and what was subtracted. A named party's own row records its later steps; a re-contact or re-sent agreement is not a new entry."

*Rejected as already covered or single-deal: a range given as a ceiling (E13 already fills a bidder's own range; evening ruling 2), a sponsor's own funds (E12 already names them), a round cross-reference at closing event 1 (E8 covers it), sTec H 05/23, and the Datalink letter reading (settled). One Fable xhigh reader then read the whole text for contradictions, terms and cross-references; its four line-neutral fixes are in the text above.*

### Rulings of 1 December 2026 (Phase 3 — Instruction v1.3 simplification)

Austin approved Instruction **v1.3** after an independent GPT-6.2-Astra and Gemini 4 Neon specification panel, keeping 100% compatibility with the Version 1 four-sheet, 29-column schema (`schema.py`, `derive_analysis.py`, cockpit, and all 32 existing v1.2 workbooks). Instruction SHA-256 `c7a4bcb59b5a51685034f85a5d4e3d3b1434d4649cd5645d5e5f9c1315fd8989` (248 lines, 5,365 real words / 5,844 `wc -w` tokens, down from 397 lines / 9,139 words).

1. **Five bid condition sub-columns retained (settled post–August voice notes).** In a meeting after Alex's August 2026 voice notes, Austin and Alex agreed to keep all five condition sub-columns (`Due diligence`, `Financing`, `Regulatory`, `Antitrust`, `Exclusivity`) alongside the summary `Conditions` column. All five stay in Instruction v1.3 and downstream tools; do not re-propose removing them from the August voice-note text.
2. **Plain-English, bureaucracy-free rewrite (v1.3).** Removed `E1–E14` / `D1–D5` code jargon, multi-section duplication, the dropped Meredith spin-off clause (9 Oct ruling 4), the 4-slot Note ordering rule (keeping `Same as #n` first and all downstream parser strings intact), and the standalone Examples section (folded into compact decision tables in natural deal order). Header reads `v1.3` without `Version 1` in the first 600 characters so `cockpit/instructions.py:header_version()` detects `v1.3`.
3. **Dates simplified while preserving strict chronological order.** Retired arbitrary sub-month calendar formulas (`early 1–10 / mid 11–19 / late 20–end`, `week of +6`) in favor of exact days, natural endpoints for real ranges/months/quarters, and blank unsupported sides. Strict event order (`#` order, non-decreasing Excel `Sort date`, `Round opened` first before same-day exits) stays unchanged. `check_lean.py` accepts an order-preserving raised `Sort date` (`Sort date == previous_sort`) with a gentle warning (`date.sort_raised_unnoted`) if unnoted, while keeping real date typos and decreasing `Sort date` as hard errors.
4. **Mandatory LLM-written `R` review items retired; ceremony warnings removed.** Extractors now raise only up to 5 substantive `Q` Questions plus the mandatory `Process:` Question (automated checks live in `review_list.py`; `R` rows remain fully accepted by `check_lean.py` and the cockpit for existing v1.2 workbooks). In `check_lean.py`, retired `questions.reverse_link`, `questions.length`, and `facts.account_sentences`; allowed `H1:`/`H2:`/`H3:` anywhere in a Heavy bid's `Note`; and softened `ledger.note_length` to warn at >50 words and error only at >75 words.

### Rulings of 2 December 2026 (v1.3 general wording clarifications)

Austin approved three general wording clarifications to Instruction **v1.3** following the blind grading of `v13-eval-2026-12-01` (Kraton and Synacor across GPT-6.2-Sol, Gemini 4 Neon, and Claude Opus 5.5). Instruction SHA-256 `dbaaa3dc3a32302b3c3ab1b246d7c4f8026ec6de9346f6b6c82dac7821a5b144` (248 lines, 5,881 `wc -w`).

1. **Partial-only parties earn only `Other-scope bid` rows.** Explicitly excluded partial-only parties from `Contact`, `NDA signed`, and `Target interest`/`Bidder interest` rows (recording any partial-only NDA or contact in the `Other-scope bid` row's `Note`).
2. **Target-side `Other material event` rows leave `Count` blank.** Clarified that `Count` holds bidder units on bidder rows and stays blank on target-side rows (requirements, price feedback, board decisions).
3. **`Financing` override requires affirmative filing language.** Aligned the v1.3 table text with the 9 October 2026 ruling (`DECISIONS.md` ruling 3): the `Contingent` override applies only if the filing affirmatively says the bid lacks firm/committed financing or is still arranging it.

### Rulings of 9 December 2026 (Instruction v1.4 — first-principles rewrite and locked-in econometric choices)

Austin approved rewriting `SEC_Deal_Ledger_Extraction_Instruction.md` from first principles as Instruction **v1.4** (strictly without em dashes), locking in the remaining econometric choices (A–E plus the formal-upgrade deduplication guard and audit refinements) while keeping 100% compatibility with the Version 1 four-sheet, 29-column schema (`Deal ledger` 29 columns, `Rounds` 10 columns, `Questions` 7 columns, `Deal facts` 17 fields, and all `schema.py` controlled vocabularies). Instruction SHA-256 `90d55ecc4439e19c31ae00ef71a1ba3ee98721adadb8da2b2e4a3b11eb9f3d98` (275 lines, 6,833 `wc -w`, zero em dashes; header detects as `v1.4` via `cockpit/instructions.py:header_version()` with no `"Version 1"` in the first 600 characters).

1. **First-principles rewrite grounded in the five econometric pillars.** Rebuilt all eight sections cleanly from the paper's five structural measurement objects — (1) competition and actor-separated selection, (2) auction architecture, (3) formality and conditionality at communication, (4) chronological order and offer progression, and (5) upfront valuation, consideration, and information asymmetry — eliminating single-deal patchwork examples, em dashes, and internal code jargon. Established the canonical 8-section map (`Section 1`–`Section 8`) to replace defunct v1.2 `E1–E14`/`D1–D5`/`Part B`/`Part F` citations across `check_lean.py`, `derive_analysis.py`, `schema.py`, and `cockpit/workspace.py`.
2. **(A) Vague bidder counts — honest ranges baseline (`count_ranges` default: `bounds`).** Extractors put only an exact positive integer in `Count`; whenever the filing states a numeric range (`10-12`, `between 10 and 12`), a qualified phrase (`more than 10`, `approximately 20`, `nearly 15`, `several`), or omits the size (`unknown`), `Count` stays blank with `Count: <filing phrase>` in `Note` (words, not symbols, plus `less`/`excluding` when subtracting named rows). Downstream `derive_analysis.py` treats honest `[live_lo, live_hi]` ranges as baseline (`approximately`/`about`/`around` as open hard bounds with `live_point = N` for sensitivity; `nearly N` as hard bounds `[1, max(1, N - 1)]` with `live_point = max(1, N - 1)` for sensitivity).
3. **(B.1) Formality and Unclear conditions — `T1` baseline plus combined `T1_T2`.** Extractors code `Formality`, `Conditions`, and prices independently at communication without manually downgrading `Formal` bids for `Heavy` conditions or price ranges. Downstream `derive_analysis.py` confirms `T1` (keep `Formal` unless `Conditions = Heavy`) as baseline, keeps `T1u` as robustness, and adds `T1_T2` (downgrading both `Heavy` conditions and price ranges/one-sided bounds/invalid prices to `Informal`, while keeping unpriced non-Heavy Formal bids at `T0`) alongside `T0..T3`.
4. **(B.2) Non-enforced deadlines — `Passed without action` mapped to `extended`, `Unclear` to `missing`.** Sharpened Section 4's boundary between `Passed without action` (filing affirmatively shows bidding or talks continued past the due date with no decisive cut or new due date — e.g., board review or price feedback followed by continuing talks, a de facto extension) and `Unclear` (filing goes silent after the due date, or reports at most an internal board review with no further continuation). Downstream `derive_analysis.py` maps `Passed without action` to `"extended"` and keeps `Unclear` as `"missing"`.
5. **(C) Inferred and silent exits — bidder-only dropout/censoring guardrail.** Section 7 explicitly separates **bidder-side exits** (`Withdrew`, `Did not submit`) from **target-side exclusions** (`Dropped by target`, `Not selected at signing`). All exits remove units from active rival counts (`live_lo`/`live_hi`/`live_point`), while downstream structural likelihood coding (`C1` `dropout` baseline; `C2` `censoring` robustness) applies **strictly** to `exit_actor == "bidder"`; target-side exclusions (`exit_actor == "target"`) are labeled `"target_exclusion"` in both columns and never treated as bidder dropout or censoring.
6. **(D) CVR and earnout pricing — upfront baseline plus contingent value covariate (Option 3).** Extractors record guaranteed upfront per-share value strictly in `Price low`/`Price high` (never adding CVRs/earnouts, and never dropping a stated upfront base price when a CVR/earnout is unquantified) and record `CVR/earnout = Y` plus the stated per-share maximum in `CVR/earnout value`. Downstream `derive_analysis.py` preserves upfront `price_low`/`price_high` paired with `cvr_earnout`/`cvr_value` for $P_{\text{eff}} = P_{\text{upfront}} + \lambda \cdot \text{CVR}_{\max}$, nesting $\lambda = 0$ (upfront) and $\lambda = 1$ (`package_low`/`package_high`) as robustness without dropping unquantified-CVR bids from the Option 3 baseline.
7. **(E) Regulatory and antitrust risk (F8 settled).** Supersedes the 27 September 2026 deferral of F8: `Regulatory` and `Antitrust` remain separate columns, and `Regulatory = Concern` (including `Antitrust = Y`) blocks `Conditions = None` while **never** triggering `Heavy` or downgrading `Formality`. An otherwise clean silent `Formal` bid meeting every `None` requirement except `Regulatory = Concern` lands in **`Light`** (not `Unclear`), so `Regulatory = Concern` never downgrades clean `Formal` strategic bids under either `T1` or `T1u`.
8. **(F) Formal-upgrade deduplication guard, `Same offer` vs. `Revision` boundary, and CVR additions.** Section 5 cleanly separates `Same offer` (within an unbroken participation spell, holding/confirming the prior offer even when stage, `Formality`, or conditions clear -> `Same as #n`, copying cols 8-12 and coding conditions at the new date), `Confirmation by documents`, post-re-entry fresh offers (never `Same as #n` pointing before an exit), and `Revision` (changes to price, mix, CVR/earnout, returns to older prices, conditions on proceeding, or substantive terms without confirming prior price). Downstream `derive_analysis.py` includes `cvr_flag` in `price_key` so adding an unquantified CVR at the same upfront price is preserved as a new observation, counts post-re-entry bids as fresh spells, sets `formal_upgrade` on primary `T1` upgrades only (preventing `T0`/`T1u`/`T3`-only flips from double-counting in baseline `T1`), and exports `formal_upgrade_readings` for per-reading robustness filtering.

### Rulings of 10 December 2026 (Instruction v2.0 - ledger-json-v1 cutover)

Austin approved promoting cleaned Arm B (`_dev/exp/brief_arm_b.md`) to root `SEC_Deal_Ledger_Extraction_Instruction.md` as Instruction **v2.0** (`ledger-json-v1` flat, sparse relational JSON at `extraction/<deal>.json`), retiring Arm A (Excel editing/parsing) and Arm C (short brief), and cutting the cockpit and pipeline cleanly over to native JSON. Instruction SHA-256 `077b054c6c446f71f1ed4ccf2b8b71f71ce963a835dfa9b213ca2a02dd56f90f` (290 lines, 7,459 words, zero em dashes; header detects as `v2.0` via `cockpit/instructions.py:header_version()` with no `"Version 1"` in the first 600 characters).

1. **JSON-only cutover and Arm A / Arm C retirement.** Retired Excel workbook editing/parsing (Arm A) and the compressed Arm C pilot brief; updated `AGENTS.md` to `ledger-json-v1` only (no Excel/legacy fallbacks) and removed retired Excel-era modules (`schema.py`, `check_lean.py`, `derive_analysis.py`, `review_list.py`, `diff_workbooks.py`, `ledger/compare.py`, and `_dev/exp/`). Promoted cleaned Arm B as `SEC_Deal_Ledger_Extraction_Instruction.md` (`v2.0`) with all anti-slop trims (no Layer-1/Layer-3/T0-T3/H1-H3 extractor prose leaks, strict `nda_signed` with `reused_nda: true`, same-day due-date ordering, draft-merger-agreement `not_final` boundary, and non-duplicate bid-embedded exclusivity).
2. **Essential read-only Excel audit export.** Preserved read-only Excel audit download as a first-class workflow for Alex: generated on demand in memory from JSON via `ledger/project.py:project_xlsx_bytes()` in a single `openpyxl` pass (`Deal ledger`, `Rounds`, `Parties`, `Questions & Flags`, `Deal facts`, plus clickable EDGAR `Source` sheet from `cockpit/provenance.py`).
3. **Four coding rulings (verified 10 December 2026):**
   - **Ruling 4.1 (Silent-only missed-deadline exits):** Keep reported exits as reported; never move a reported exit back to an earlier missed due date (Priority 3). Preserve stage-opening exclusions (Priority 1, e.g. sTec Company H): if an uninvited bidder later reports stopping, its exit stays at stage opening (`dropped_by_target`) with the later report supplying `exit_reason` and `quote`, and no second exit.
   - **Ruling 4.2 (`would_not_improve` vs. `withdrew`):** A bidder that declines to raise while its offer stands stays live until the target excludes it or signs with a rival, then exits target-side (`dropped_by_target` or `not_selected_at_signing`) with `exit_reason: "would_not_improve"`. Use `withdrew` only where the bidder says it is stopping or withdraws its offer.
   - **Ruling 4.3 (Strict draft-DCL financing rule):** Draft or unsigned debt commitment letters alone are not `contingent`: unless the bid qualifies as `committed` or `not_needed`, code `not_stated` and note them (never overriding `committed`, and excluding unapproved terms such as lender diligence, marketing periods, reverse termination fees, or financing-failure remedies).
   - **Ruling 4.4 (Standalone contract markup):** Changes no formality; F1 and F2 stand unchanged.
4. **Kraton Party J unbroken spell and Option A (supersedes 28 September rulings 1 and 5 on Kraton J).** Kraton Party J stays one unbroken participation spell (exiting `dropped_by_target` on 2021-07-20), explicitly superseding the 28 September 2026 rulings 1 and 5 codings of Kraton J as `Did not submit` June 29 and `Re-entered` July 19. Priority 3 (`missed_deadline`) undo extends to a later bid considered by the target in the same process without explicit exclusion (keeping Priority 2 `rival_exclusivity` undo as `None`). In `ledger/derive.py`, Option A yields an automatic exit to a later bid strictly inside the current spell, only on Priority 1 (when not in `explicit_exclusion_ids`) or Priority 3/4 (never Priority 2 `rival_exclusivity`), only on non-`uninvited` bids (`uninvited` is not `true`), and only when the target considered the bid or the extraction records a non-Priority-5 (`!= "not_selected_at_signing"`) exit after the bid. Ignored unsolicited (`uninvited: true`) bids never revive an excluded bidder and are exempted from `block.bid_after_exit`.
5. **Full rival-count `block.*` hard blocks and `from_cohort_ids` cross-cohort linking.** All nine rival-count accounting failures hard-block a deal (`block.bid_after_exit`, `block.live_after_signing`, `block.participation_underflow`, `block.duplicate_exit`, `block.exit_no_entry`, `block.reentry_without_exit`, `block.zero_live_units`, `block.cohort_overcount`, and `block.signing_no_entry` in processes with prior whole-company bids or NDAs) and exclude it from `store.py` estimation tables alongside schema-invalid JSONs. Unified exact cohort-link event types across instruction, `spec.py`, `validate.py`, and `derive.py`: single-bidder `from_cohort_id` and `outside_cohorts` are allowed only on the 8 single-bidder non-exit types (`contact`, `target_interest`, `bidder_interest`, `nda_signed`, `stage_admission`, `bid`, `bid_reaffirmed`, `re_entered`; forbidden on exits and cohorts), while cohort-level `from_cohort_ids` is allowed only on the 3 unsplit step-aggregate cohort types (`bid`, `bid_reaffirmed`, `stage_admission`), enabling clean cross-cohort subset tracking (resolving Providence & Worcester's `25 -> 8 -> 6 -> 2 -> 3 -> 4 -> 3 -> 0` path at the root).
6. **Locked cockpit defaults.** Single-cut native `ledger-json-v1` cockpit (SQLite `revisions.snapshot`, in-memory `validate.py` + `derive.py`, no stateful flag worklist); single shared `Reviewed` sign-off per deal (`deal_review` `PRIMARY KEY (slug)` kept as-is); default runner Gemini 4 Neon (`neon4`, default effort `xhigh`) with 1 automatic bounded mechanical repair pass (`--repair-from`) when `validate.py` reports `error_count > 0`; first-class **Download JSON** and **Download Excel** audit downloads in the UI and export API.

### Rulings of 11 December 2026 (PR #35 fix round)

Austin approved three rulings after the PR #35 review and verification round. Instruction SHA-256 `549965e6f85d6f992cb0a7ea824974446b725d90ea58f6dfa98e773ab5104550` (290 lines, 7,474 words, zero em dashes; header still detects as `v2.0`).

1. **Stage admission is recorded under the admitted bidder or cohort (Decision 6A, Option A1).** Removed the `"target"` with `invited_party_ids` form of `stage_admission` from the Instruction event table. Multi-party stage openings use `round_opened` with `invited_party_ids`. `validate.py` already rejected a target `stage_admission`, and the rival-count passes in `ledger/derive.py` never entered bidders from one. None of the 5 `stage_admission` events in the six pilot Arm B ledgers used the target form.
2. **Rival exclusivity is a lockout date (Decision 6B, Option B1; amends Ruling 4.1 of 10 December).** Both target-side lockouts, stage-opening exclusion (Priority 1) and exclusivity executed with a rival (Priority 2), anchor a later reported exit at the lockout date as `dropped_by_target`, with the later report supplying `exit_reason` and `quote`, and no second exit. Reported exits are otherwise kept as reported and are never moved back to an earlier missed due date (Priority 3). `ledger/derive.py` already behaved this way; the Instruction text now matches it.
3. **Live rival counts are recounted directly (Item 2).** `ledger/derive.py` computes each process's live bounds as its live named bidders plus each open cohort's remaining bounds, replacing the running accumulator. An open-ended partial cohort exit (`at_least`, `more_than`, `approx`, `several`, `some`, `unknown`) lowers only that cohort's own lower bound, never another cohort's or a named bidder's.

### Rulings of 12 December 2026 (Phase 2 minimalist schema cutover and Instruction v2.0 trim)

Austin approved the Phase 2 minimalist schema cutover (`ledger-json-v1`, 30 event types) and trimming `SEC_Deal_Ledger_Extraction_Instruction.md` to remove sparsity/validator/date-shorthand rules (handled by `normalize()` and deterministic `sort_date`) and downstream Layer-3 derivation prose while keeping 100% of domain reading judgment. Instruction SHA-256 `cf1da0710237d58943737afb9b1efb9ccbbe8bc4f98c8c3553e9e12be47bb684` (210 lines, 4,553 real words / 4,829 `wc -w` tokens, zero em dashes, LF-only; header detects as `v2.0`).

1. **Streamlined `ledger-json-v1` input contract (30 event types).** Folded input `rounds[]` metadata into `round_opened` (`round_id`, `round_num`, `opening_trigger`, `finality`, `invited_ids`, `excluded_ids`, `note`); removed `sort_date`, `sort_date_raised`, `sets_due_date`, `sets_due_date_text`, `due_date_status`, and `in_definitive_negotiation`; moved target advisers from `parties[]`/`adviser_engaged`/`adviser_ended` into `deal.advisers[]` (`name`, `role: "financial" | "legal"`, optional `engaged_date`, optional `note`); derived `deal.acquirer_id`, `signed_date`, and `announced_date` downstream; unified `bid_reaffirmed` into `bid` + `reaffirms_prior: true` (with optional `same_offer_as` only to disambiguate simultaneous `alternative_to` bids); replaced `whole_company_signing: false` with sparse `partial_signing: true`; and consolidated the five cohort-link fields into `count.named_ids`, `from_cohorts`, and `outside_cohorts: true`.
2. **Explicit general domain boundaries preserved and sharpened.** Retained all general econometric reading rules and made all four unseen-regression boundaries explicit: (a) sponsor-owned portfolio companies are `"strategic"`, (b) follow-up BAFO/improvement requests inside an `"announced_final"` round continue that round, (c) non-entrants (contacted/sounded-out parties that never entered via NDA, whole-company bid, or stage admission) never receive `withdrew` or any exit event, and (d) `reaffirms_prior` / `same_offer_as` apply only to a still-standing offer in an unbroken spell (never post-re-entry, post-expiry, after an intervening different price, or on standalone markups outside definitive negotiation). Aligned exit guidance with the Phase 1/2 ban on silent `inferred: true` + `exit_reason: "not_stated"` auto-closure boilerplate (while keeping reported exits, stated-reason `dropped_by_target`, and arithmetic-inferred `withdrew`), same-day P1 vs. P3 chronological ordering, and banning `party_id == "target"` on `exclusivity_changed(granted/extended)`.
3. **Adversarial review wording clarifications (F3, F10, F12a, F12b).** Clarified that `definitive_negotiation` lists selected bidder(s) in `invited_ids`, `round_id` is unique across the deal while `round_num` restarts at 1 per process, `cohort_remainder` closes all remaining members of an imprecise or partially-emerged cohort on cohort exits, and `round_opened.note` summarizes how the round opened and any stated admitted count (matching contemporaneous coding and note length caps).

</details>

## Current files

The earlier v2.1 text at `4730fa6` used instruction SHA-256 `3fb3a5aa3c43a0a667211d65ed8359bb5c2972daae33e1d7d36a7111e4b655b7`.
The guide audit clarified timing, invitees, commitment evidence, standing offers, exits and units within the same v2.1 cutover.

Instruction SHA-256 `48ea469d15a1f957a4febe0f3d95523b9f1e60686b33c6fff3c8f55ad14a36f4`

Schema SHA-256 `621cdd16326d874f371e2df3cb881f1af2788de29d8079ebc5e382ef3060d378`
