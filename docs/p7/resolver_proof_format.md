# P7.1 & P7.2 Notes

- **Worked mixed-scale example**: `1,234.56 lakhs` (`q=100_000` paise) vs `12.35 crore` (`q=10_000_000` paise) -> `tolerance_minor = ceil((100_000 + 10_000_000)/2) = 5_050_000` paise (`Rs 50,500`). Difference `Rs 44,000` (`4_400_000` paise) satisfies within tolerance.
- **Resolver proof format (`docs/p7/resolver_proof_format.md`)**: Every `Resolution` returned by `balanciv_ocr.resolver.resolve_cells()` carries `proof = {constraints, residuals, tolerances, candidates_tried, cost_margin, suspected_scale_factor}`.
- **Undetectable classes documented**:
  1. Compensating errors inside a single constraint (two cells offset identically -> stays below `V3` unless cross-constraint evidence exists).
  2. Transpositions preserving the sum -> flagged `AMBIGUOUS` (`V0`).
  3. Identical misreads across two non-independent passes -> `second_opinion_independent=False` blocks `V2`.
