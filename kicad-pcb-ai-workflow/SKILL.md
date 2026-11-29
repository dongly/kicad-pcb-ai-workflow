---
name: kicad-pcb-ai-workflow
description: "KiCad PCB/schematic Skill: G1–G4 knowledge reuse, Konnect single writer, KiCad CLI verification, one working project, compact context."
---

# KiCad PCB AI Skill R10 — Single Workspace, Minimal Context

## Non-negotiable execution rules

1. **One authoritative working project.** If `CURRENT_PROJECT.json` exists, run `workflow.py workspace ROOT --action status` first. Continue ordinary symbol creation, net edits, placement, routing and silkscreen edits within the registered `01_WORKING/` project. **Do not run init/build or generate a new schematic candidate for every incremental edit.** Create separate candidates only for initial creation, high-risk tests, milestones or final freeze. Before a new schematic symbol batch, require the source-bound [pre-placement gate](references/schematic-preplacement.md): independent topology, occupied/keep-out/field/label/pin-space reservation, trial routes, and exact receipt revalidation. A feasible plan is not an actual native KiCad edit or verified ERC. Do not guess a legacy project’s latest copy. See [workspace and context policy](references/workspace-and-token-policy.md).
2. **Single EDA writer with first-use postchecks.** Konnect MCP performs active EDA writes, Python plans/audits and KiCad CLI checks saved results. Dynamically discover tools; L0 reads and bounded L1/L2 first-use edits do not require blanket fixture acceptance, but do require current target/schema, explicit authorization, save and immediate readback. Unknown changes stay unapproved until verified; L3 destructive tools require isolated acceptance. Never silently retry or switch to pcbnew.
3. **Manufacturer data cache first.** Node 3 looks up exact manufacturer, MPN and package before fetching external sources. Reuse frozen cards at G1/6, G2/7, G3/9 and G4/11; revisit only missing/stale/conflicting sources. Check every project independently. See [device knowledge](references/device-knowledge.md).
4. **Independent engineering gates.** Never invent electrical, SI/PI or fab parameters. Check each actual design and current rule. Native ERC/DRC, sourced AI review and engineer approval are independent; changed inputs invalidate affected evidence. Manufacturing output remains `EXPORTED_NOT_RELEASED`; CAM/factory EQ, prototype tests and ECO require separate external authority. Do not delete historical projects or evidence.
5. **Context-efficient reading without reduced checks.** Load only the current task's module. Start with `status --format compact`, knowledge `brief` or `report-brief`; expand relevant exceptions and cited figures only. Preserve full disk evidence; gates validate full files, never summaries.
6. **Minimal edits to existing schematics.** When modifying an existing schematic, make localized fine adjustments on its existing sheet(s) by default. Preserve the current sheet structure and existing component placement and routing; do not reorganize the design, redraw whole sections, or move circuitry to other sheets unless the user explicitly instructs you to. If a broader change seems necessary, explain why and ask first.

## Schematic composition checks

1. **Plan the page.** Before placing symbols, use `schematic_style.py --plan-input page-plan.json` to choose one sheet with functional frames or a hierarchical root plus child sheets.
2. **Separate functions.** If multiple functional circuits share one sheet, visually group/separate them with straight graphical divider lines and/or rectangular frames. Group every simple discrete circuit (its resistors, capacitors and power symbols) inside one visible frame or give it its own sheet; the overlap audit reports `DISCRETE_GROUP.UNGROUPED` when a loose cluster of discrete parts has no enclosing functional frame. Keep these graphics clear of symbols, wires, labels, and text; never use electrical wires as borders.
3. **Minimize discrete-component circuits.** Especially avoid few-pin parts (2-pin resistors, capacitors, diodes, small transistors): prefer the integrated or configurable functions the main ICs already provide over building discrete equivalents, add discrete parts only where the datasheet requires them (decoupling, protection, precision dividers), and keep the required ones inside the frame of the circuit they serve.
4. **Default to hierarchy.** With more than one functional module the planner recommends a root overview plus real child `.kicad_sch` files. A single page needs an explicit `prefer_hierarchy=false` and a stated reason.
5. **Choose label scope deliberately.** Do not use global labels as the default way to connect blocks or sheets. Cross-sheet signals use hierarchical labels in the child bound to matching sheet pins in the parent (`add_hierarchical_sheet` → `add_schematic_net_label label_type=hierarchical_label` → `import_sheet_pins` → `validate_sheet_pins`). Use local labels inside one sheet; reserve global labels for the few genuinely board-wide nets listed in `composition.labels.allow_global_labels`, which the G1 style gate enforces (`LABEL_POLICY.GLOBAL`).
6. **Wire local connections directly.** Within each simple circuit and self-contained unit circuit, prefer direct real pin-to-pin wires; reserve labels for links that leave the functional block or cross a sheet.
7. **Allow verified pin-to-pin contact.** Two aligned component pins whose connection points coincide join with no wire, junction dot, or label. Confirm such contact in the exported native netlist before relying on it.
8. **Place ordinary net labels on wire interiors.** Never place one directly on an ordinary component pin or a parent sheet-symbol pin, or at either wire end. First draw a wire out from the pin, then put the label anchor on the wire interior with the whole text over the wire (Konnect `connect_to_net`: give a `stub_length`).
9. **Place global and hierarchical labels at wire ends only.** Their anchor must terminate a wire, with the wire leaving the anchor toward the circuit; never let a label float on a bare pin.
10. **Use one global/hierarchical label per net per page.** A duplicate can silently merge unrelated segments; the overlap audit reports `LABEL.DUPLICATE_NET` on a repeat.
11. **Audit each drawing pass.** For a complete geometry screen, get current Konnect `get_schematic_layout` JSON for every sheet and pass one `--layout SHEET=layout.json` per sheet to `schematic_overlap.py --png --output-dir NEW_DIR` (needs `pypdfium2`). Missing or mistyped layouts make the report `INCOMPLETE`, never clear; symbol bodies, including power-symbol/component collisions, and discrete-part grouping cannot be screened without them. The same audit screens worksheet-border crossings (`OVER_FRAME.WIRE/.TEXT/.SYMBOL`); sheets without a detectable worksheet border are listed under `manual_remaining`. Any finding blocks G1; KiCad ERC checks neither text nor graphic overlap.
12. **Review overlap and readability separately.** The `STROKE` section compares drawn strokes in the SVG export, so wire-through-text and text-on-text are decided by exact ink contact. The PNG is only for judging readability; no script measures it.
13. **Keep reference/value fields with their owner.** Keep each component's fields close to its own symbol. With multiple components, each field must be clearly associated with its owner and closer to its own symbol than to any other; if crowded, adjust the local layout rather than moving the field far away or over another symbol.
14. **Protect title and note regions.** Reserve the actual worksheet title block and note regions, and keep every wire, text and symbol inside the worksheet content border; the overlap audit reports `OVER_FRAME.WIRE`, `OVER_FRAME.TEXT` or `OVER_FRAME.SYMBOL` on anything crossing it.
15. **Orient power symbols for clarity.** Use native KiCad power-library symbols for explicit positive/ground rails. Power symbols may be vertical or horizontal; choose whichever is clearer while keeping the electrical anchor connected to the intended net.
16. **Do not label power nets.** Every rail in `composition.power.rails` must appear as a `power:` symbol, `allow_rail_labels` must be empty, and the gate reports `POWER_SYMBOL_POLICY.LABEL` otherwise.
17. **Require a bound G1 composition policy.** A new schematic's G1 style policy must opt into `composition.required=true` and bind actual rendered geometry and a complete object inventory.
18. **Treat automated checks as screening, not visual proof.** `schematic_style.py` screens keep-outs, rail symbols, and sheet hierarchy, but no geometry screen proves visual quality without a real page review. Do not generate unverified layout geometry or claim automatic placement. See [composition checks](references/schematic-composition-gates.md).
19. **Use genuine symbol geometry before placement.** Before any new symbol-placement batch, prefer `geometry_mode=native_auto` and extract genuine KiCad symbol graphics, pins, fields and current instance positions via [`schematic_native_geometry.py`](references/schematic-native-geometry.md). Do not invent per-symbol rectangles. Worksheet title-block regions require project-specific source evidence, and conservative font bounds still need KiCad render review. Reuse geometry/source SHA hashes at the fast second gate without rerunning A*.

## Mandatory PCB routing sequence (seven stages; Freerouting 2.5.0 scoped)

After G3 placement-only review (never run full DRC at G3), read [the seven-stage routing contract](references/freerouting-seven-stage.md), [power/neckdown and backend constraints](references/constraint-routing.md), and [PCB module](references/module-pcb.md).

1. Inventory **all actual** schematic XML/KiCad nets and (ref,pin)/(pad) endpoints; classify each power/critical/ordinary/GND net and record intended current and priority. Unknown net = BLOCKED.
2. Confirm manufacturer, layers/copper, effective KiCad NetClass and custom rules, widths/clearances/vias/stackup/angle policy. Apply via accepted Konnect writer and **read actual effective rule state back**. A JSON rule request alone is NOT an applied rule.
3. Route and preserve critical nets first (power, RF, differential, timing, switching loops, Kelvin and return paths). Confirm actual saved geometry and lock/protection evidence.
4. Use verified Freerouting **2.5.0 DSN->SES** only for eligible ordinary nets, with explicit reviewed DSN/rules hashes and `-inc` excluded **NetClasses** including GND and critical. Verify class membership from KiCad; a class name in the DSN is insufficient. Never route ordinary GND tracks.
5. Import SES via authorized Konnect/KiCad into isolated PCB candidate. Save/read back and run `routing_seven_stage.py audit-import` for source-hash, protected copper/objects, H/V/45, minimum width, layer, via and net parity checks. Treat failed/partial import as BLOCKED.
6. Only bounded retries or approved local native repair, with a new source-bound checkpoint and explicit net/rip-up scope; never silently relax manufacturer constraints, power trunk width (+0.254 mm), approved localized pad neckdowns, RF/impedance, clearances or GND policy.
7. Refill verified GND copper, confirm actual returns/connection, save/reload, independent complete KiCad **native DRC at G4** (including unconnected), final geometry audit, SI/PI/thermal when applicable and engineering G4 sign-off. Failed/missing proofs = BLOCKED; no implicit manufacturing release.

`routing_seven_stage.py` is a **read-only stage planner and after-import board auditor**, not a Freerouting invocation engine, KiCad writer, native DRC runner or G4 approval. Its success cannot replace live Konnect/KiCad end-to-end evidence. Run via `workflow.py run PROJECT --bundle BUNDLE --task pcb.routing_seven_plan --routing-stage-config CONFIG` (also `pcb.routing_import_audit`, `pcb.routing_final_audit`).

## Task-based reference routing

**Native case coverage (2026-11-21):** The repository's single-copper 8×8 LED example completed Windows/KiCad 10.0.8 schematic/PCB work, zero-warning native ERC/DRC and checked Gerber/BOM engineering exports. Placed-field repair required a separately built open Konnect extension; stock 0.13.0/0.14.1 lacks that interface. This is one case, not an all-board/all-platform or full 16-node certification. Read [silkscreen/field repair](references/pcb-silkscreen-fields.md) for those warnings and [engineering export checks](references/engineering-export-lessons.md) for single-copper/job/BOM pitfalls. Factory CAM and hardware tests remain external.

| Requested task | Read first |
|---|---|
| Connection, environment, workspace | [module-environment](references/module-environment.md) |
| Requirements, architecture, manufacturer references | [module-requirements](references/module-requirements.md) |
| Symbols, pin maps, footprints | [module-resources](references/module-resources.md) |
| Schematic editing, actual nets, G1 | [module-schematic](references/module-schematic.md) |
| PCB constraints, placement, routing, copper | [module-pcb](references/module-pcb.md) |
| High-speed/PI only when applicable | [module-high-speed](references/module-high-speed.md) |
| DFX/NPI, review, manufacturing candidate | [module-manufacturing](references/module-manufacturing.md) |
| External prototype/ECO only if separately requested | [module-lifecycle](references/module-lifecycle.md) |

Use `python scripts/workflow.py modules --intent schematic` only when needed. Escalation references: [16 nodes](references/latest-complete-workflow.md) · [Konnect capabilities](references/konnect-capability-migration.md).

## Workspace structure

```text
/project/
  01_WORKING/       Project.kicad_pro + .kicad_sch + .kicad_pcb
  02_CHECKPOINTS/   Immutable milestone/high-risk backups only
  03_REPORTS/       Full ERC, DRC, G1–G4 and other evidence
  04_RELEASE/       Isolated, never implicitly approved deliverables
  CURRENT_PROJECT.json  # Authoritative navigation index, never approval
```

```bash
# First place the complete project and relative library resources in 01_WORKING.
python scripts/workflow.py workspace /project --action init --project-file 01_WORKING/Project.kicad_pro --apply
python scripts/workflow.py workspace /project --action status
python scripts/workflow.py workspace /project --action inventory  # Classify only, preserve files
python scripts/workflow.py workspace /project --action checkpoint --label G1-approved --apply
python scripts/workflow.py status /project --bundle control-r1 --format compact
python scripts/workflow.py report-brief /project/03_REPORTS/G1/checks.json --limit 6
```

For connection checks, perform one sufficient read; no automatic test boards. Writes require authorization and target validation. For routing: fab rules → net classes → critical nets → Konnect batches → saved readback → native DRC → G4. Planning is not execution.

Manufacturing uses guarded `--mode mass_production` and [DFX/NPI](references/dfx-npi.md); `--mode prototype` cannot authorize release. `npi_release.py` requires current CAM/factory evidence and engineer sign-off; no context optimization bypasses release gates.

**Schematic two-stage workflow:** Check independent pin/net contracts, title-block exclusion, real object/text collisions and valid label/pin anchors before placement. Search declared legal orthogonal rotations and compare bounded candidate scores. Treat density, trial-route length/bends and solver budgets as *advisories*: uncertain routing allows symbol placement only, not wiring acceptance. Recheck plan/source SHA without repeating A*, then check actual saved geometry, native netlist/ERC and visual evidence after each Konnect edit. See [pre-placement](references/schematic-preplacement.md).

**Rules-before-PCB-placement:** After G2, synchronize the PCB from the schematic (KiCad F8); apply actual fab/stackup/netclass/Board Setup constraints before moving footprints. Run `pcb.layout_preflight` (native effective rules, current physical minima and PCB/XML net parity) before `pcb.layout_plan` (local module placement followed by whole-board coordination). Plans are read-only: use one Konnect writer, save and read back actual footprint positions, then run `pcb.placement_pre` / `placement_review.py --phase pre_route` for the **G3 layout-only gate, with NO full-board DRC or zero-unconnected requirement**. After G3, route all required nets, finish power/GND and refill copper; only then run `pcb.prepare` (full native DRC) and `pcb.gate` for G4. See [PCB module layout](references/pcb-module-layout.md).

**Explicit JLCPCB fabrication confirmation before PCB placement:** For ordinary 2/4/6/8-layer rigid FR-4, first use `pcb.fab_preview` to show actual project layer count, conservative manufacturer-informed design rules, and the official capability limits side by side. STOP for the actual user's explicit approval before `pcb.fab_confirm --apply`. Do not fabricate user consent or treat the preview as applied rules. Konnect is the only KiCad writer: apply the selected real Board Setup/stackup, then require native readback and current `fab_approval` in `pcb.layout_preflight` before `pcb.layout_plan`. See [user-confirmed manufacturing baseline](references/jlcpcb-fab-confirmation.md).

**Courtyard-first geometry for G3:** The read-only `pcb.layout_plan` now screens supported actual courtyard polygons with the approved additional courtyard gap and recognized KiCad custom `courtyard_clearance`, fixed NPTH holes, footprint-disallow zones, fixed/connector/RF anchors, and declared pin-level decoupling/proximity limits before proposing positions. Unknown supported-scope geometry or mandatory electrical rules block instead of guessing. The candidate is *not* a DRC PASS. Konnect saved-position readback and `pcb.placement_pre` (Courtyard, mechanical, critical pin proximity and routing-corridor **placement** screening) determine G3 readiness; **do not run full-board DRC while routes are incomplete**. Full native DRC, including unconnected items, is mandatory at G4 **after routing and zone refill**. See [courtyard hard-rule pre-screen](references/pcb-courtyard-hard-rules.md).

**Routing boundary (R10 preview):** After G3, require complete named XML-net classification. Default to GND via/zone returns rather than treating GND as an ordinary A* target. Ordinary experimental A* candidates use H/V/45 segments with max 45° successive turns; supported specialized routers may need other approved geometry. For power **main trunks**, use the user-provided current table (1/1.5/2 oz only) + at least 0.254 mm of **width**, plus sourced temperature/voltage-drop floors. Fine-pitch pad entry may require **short, explicitly approved neckdown** but must never fall below the true fab absolute minimum; name exact pad/region, limit length/count, check real thermal and native effective custom rules, and widen as soon as feasible. Such mixed-width routed copper is **not implemented** in the current offline A* solver; if acceptance is missing, stop. Use [routing constraints](references/constraint-routing.md), and keep G4 full-board DRC after routing/zone refill.
