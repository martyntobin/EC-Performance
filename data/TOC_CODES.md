# Headcode operator codes

The compact headcode editor uses National Rail's two-letter passenger operator
codes (for example LNER `GR` and CrossCountry `XC`). These are separate from
TRUST business codes and from the organisation responsible for the work.

Source: [National Rail operator directory](https://www.nationalrail.co.uk/travel-information/find-a-train-company/),
checked 9 December 2026. Each linked operator page supplies its code in the title.
Examples: [LNER](https://www.nationalrail.co.uk/travel-information/operators/lner/),
[CrossCountry](https://www.nationalrail.co.uk/travel-information/operators/cross-country/),
[Lumo](https://www.nationalrail.co.uk/travel-information/operators/lumo/).

The mapping and known name aliases are in `headcodes.py`. Unrecognised/custom
organisations retain their name; no code is inferred. The stored relationship
uses the organisation ID, so changing a display label does not alter ownership.

Records store `headcode_services` as a list of `{headcode, operator_id}` pairs.
The older `headcodes` and `headcode_operator_id` fields remain compatible: codes
are unique, and the shared operator is blank for mixed operators. Reports must
use the pairs for operator-specific analysis. The Power BI feed includes the
pairs with operator names and codes, plus `headcodes_with_operators` for display.
