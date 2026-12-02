# Synthetic fixture corpus

Run `generate_test_pdfs.py` to regenerate committed outputs. Python dependencies
and Poppler setup are in the project README. `verify_fixtures.py` checks arithmetic,
hashes, PDF text/image structure, counts, and key business scenarios.

`ground_truth.json` contains extraction targets. `manifest.json` supplies processing
order, UUID v4 request IDs, SHA256, expected conflicts, and business decisions assuming
accurate extraction. Noisy-scan confidence and LLM routing are not predetermined.
There is no OCR or extraction API implementation in Day 1.

Process in manifest order against a fresh dataset. Duplicate/conflict attempts
refer to the first invoice; the split invoices share a PO. Reusing a request ID
means an idempotent retry, not a fresh attempt.

| Filename | Scenario | Expected business decision |
|---|---|---|
| inv_perfect_01.pdf | Exact 3,229.20 USD match | APPROVED |
| inv_slight_diff_02.pdf | 1.5% over authorization | APPROVED_WITH_NOTES |
| inv_large_diff_03.pdf | 6% over authorization | REJECTED |
| inv_duplicate_04a.pdf | Byte-for-byte copy of first invoice | REJECTED_DUPLICATE |
| inv_duplicate_04b.pdf | Same normalized key, different bytes | REJECTED_DUPLICATE |
| inv_conflict_amt_05.pdf | Same key, total differs | REJECTED_DUPLICATE |
| inv_conflict_date_06.pdf | Same key, date differs | REJECTED_DUPLICATE |
| inv_scanned_clean_07.pdf | Clean 300 dpi image-only PDF | APPROVED |
| inv_scanned_noisy_08.pdf | Skew/noise/low contrast | APPROVED if accurately extracted |
| inv_missing_po_09.pdf | Unique backup-plan line identifies PO-006 | APPROVED after unambiguous match |
| inv_unknown_vendor_10.pdf | Vendor outside allowlist | NEEDS_REVIEW; canonical row waits for resolution |
| inv_split_po_11a.pdf | First 3,300 / 10,000 | APPROVED |
| inv_split_po_11b.pdf | Second 3,300; cumulative 66% | APPROVED |
| inv_split_po_11c.pdf | Third 3,700; proposed cumulative 103% | NEEDS_REVIEW |
| inv_multi_po_12.pdf | Separate 400 and 600 allocations | APPROVED |

Overrun fixtures vary tax while retaining PO unit prices to isolate total tolerance
from price matching. Tax-rate validation is not a Day 1 rule. Five POs are unused
reserves; 15 POs do not imply 15 distinct invoice-to-PO mappings. All duplicate
attempts reuse PO-2026-001.

Import po_dataset.json headers into purchase_orders and nested line_items into
po_line_items with the parent ID as po_id. Import gr_dataset.json into goods_receipts.
PO lines already cache received quantities from those receipts: do not increment
them again when seeding. Runtime receipt imports must derive the cache from receipt
lines. Money and PO quantities are decimal strings; extraction ground truth uses
JSON numbers for integer quantities.

The split PO has 100 received units. The third invoice would take billed quantity
from 66 to 103 and flags QUANTITY_EXCEEDS_RECEIVED. Since it requires review, the
posted balance stays at 6,600 and 66 units. The multi-PO invoice has explicit
line-level references and no tax; allocations sum to 1,000. Tax allocation rounding
needs separate runtime tests. All documents and vendors are synthetic.
