Feature Alpha Blocking Test. Feature number FAJ 000 0001.
Test case TC-ALPHA-1 verify blocking behaviour.
Goal verify that the barred cell is not added as an SCell during downlink traffic.
Scope single node intra-gNB carrier aggregation blocking path with one UE.
Method configure the cell as barred, start logging, attach the UE, run downlink traffic, stop logging, roll back.
Traffic a single downlink iPerf3 flow for the configured duration.
Key MOs NRCellDU cellBarred attribute set to BARRED. UeMCCellProfile connModeUeAllowedToBarredCellType set to NONE.
Verification PASS when the trace shows all traffic stayed on the PCell and the captured iPerf3 summary records single-carrier throughput. FAIL when the barred cell is added as an SCell. The run is inconclusive and must be re-collected when no downlink traffic flowed. Evidence source the downloaded trace and the captured iPerf3 summary.
Report Alpha Blocking Test report including the trace and the iPerf3 summary.
