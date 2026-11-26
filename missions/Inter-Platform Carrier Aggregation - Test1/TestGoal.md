# Test Goal

Verify the aggregated downlink throughput of the two inter-platform NR carriers
when they are combined in 2CC Carrier Aggregation.

Form 2CC Carrier Aggregation between the Midband (MB, TDD) carrier and the
Lowband (LB, FDD) carrier across the two inter-platform gNodeBs, with the MB
carrier as the PCell (SpCell) and the LB carrier as the SCell, and measure the
aggregated UE downlink throughput with CA active. The expected aggregated DL
throughput is approximately the sum of the two carriers' individual
contributions (NRCELLA_throughput + NRCELLB_throughput).

Because this is an Inter-Platform Carrier Aggregation feature, the PCell–SCell
cell relation required for CA is a mandatory prerequisite: discover the actual
PCell and SCell candidate cells and their relation at run time (do not hardcode
cells or nodes), verify the relation exists, and ensure CA is formed (SCell
added / `sCellCandidate` ALLOWED) so the aggregated measurement can be taken. 

Expected throughput (owner-approved acceptance tolerance: ±10% of the target):
- Per-carrier reference contributions: MB approximately 1.5 Gbit/s, LB
  approximately 90 Mbit/s.
- Aggregated 2CC CA DL throughput target: approximately the sum of the two
  carriers (≈ 1.59 Gbit/s) — PASS band 1.431–1.749 Gbit/s (±10%).

The CA pair PASSES when traffic are on both carrier and the measured aggregated 
DL throughput is within ±10% of the summed target, FAILS when traffic are not on 
both carrier and the aggregated throughput is outside that band, and is INCONCLUSIVE 
when the measurement evidence is insufficient (no traffic, the counters did not 
advance, no valid traffic-aligned window, CA did not form / the SCell was not added, 
or the serving-PCell / cell-relation prerequisite is not satisfied).
