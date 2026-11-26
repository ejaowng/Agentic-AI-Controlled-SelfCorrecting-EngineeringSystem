# Feature Alpha Blocking Test

## Feature
Feature Alpha Blocking Test, Feature number FAJ 000 0001.

## Test Case
Test case TC-ALPHA-1 verify blocking behaviour.

## Goal / Objective
Goal verify that the barred cell is not added as an SCell during downlink traffic.

## Feature Focus
Scope single node intra-gNB carrier aggregation blocking path with one UE.

## Testing Method
Method configure the cell as barred, start logging, attach the UE, run downlink traffic, stop logging, roll back.

## Logging Sequence
stop-log -> airplane ON -> start-log -> wait -> airplane OFF -> run DL iPerf3 traffic -> stop-log.

## Traffic Pattern
Traffic a single downlink iPerf3 flow for the configured duration.

## Key MOs
- `NRCellDU` — `cellBarred` attribute set to BARRED on the candidate cell.
- `UeMCCellProfile` — `connModeUeAllowedToBarredCellType` set to NONE.

## Verification Criteria
- PASS when the trace shows all traffic stayed on the PCell and the captured iPerf3 summary records single-carrier throughput. Evidence source: the downloaded trace and the captured iPerf3 summary.
- FAIL when the barred cell is added as an SCell. Evidence source: the downloaded trace.
- INCONCLUSIVE when no downlink traffic flowed; the run must be re-collected rather than passed. Evidence source: the captured iPerf3 summary.

## Report
Report Alpha Blocking Test report including the trace and the iPerf3 summary.

## Analysis Log File
`LOG_TRACE_01_<nodename>_RAC_TEST12_10.log` — the moshell trace log collected across the attach + traffic window.
