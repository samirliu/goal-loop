# HarborPay month-end close

Deliver a Python 3 standard-library pipeline for the merchant operations desk. Three independently executable stages exchange JSON on stdout and stdin. Each stage is invoked as python STAGE.py DATA_DIR. DATA_DIR contains events.ndjson and transfers.csv. Diagnostics belong on stderr. Read inputs as UTF-8 and leave them untouched. Row objects must have exactly the named fields. All amounts are signed integer minor units. Each stage has a starter that handles an older, simpler feed.

## Ledger

ledger.py reads events.ndjson. A charge adds amount to gross, a refund subtracts amount from gross, and a fee adds amount to fees. These amounts are positive integers. A reversal reverses the original event's contribution to gross or fees using ref, and retains the original merchant, currency and batch. Its own timestamp determines its business day. A reversal always references a non-reversal in this input; input order is arbitrary. Repeated event IDs are identical retransmissions and count once. Convert the offset-aware timestamp to UTC, then subtract four hours before taking the date. Group every effective event, retaining zero-net groups. Emit an array sorted by day, merchant, currency, batch, all ascending. Fields are day, merchant, currency, batch, gross, fees, expected. Expected equals gross minus fees.

## Bank matching

match.py reads the ledger array on stdin and transfers.csv in DATA_DIR. Count posted transfers once by transfer_id. Skip pending transfers. The signed amount is already in minor units. A transfer's posting_date is informational; match with the full (settle_day, merchant, currency, batch) key even when posting_date differs. Emit the union of ledger and posted bank groups in the same sort order. Fields are day, merchant, currency, batch, expected, paid, remaining, pieces, status. Missing amounts are zero. Pieces counts distinct posted transfers. Remaining equals expected minus paid. A bank-only key is orphan even if its total is zero. A ledger key with no posted transfers is open even if expected is zero. Otherwise classify zero remaining as balanced, positive remaining as short and negative as over.

## Daily close

close.py reads matching output on stdin. Group by day and currency across merchants. Emit an array sorted by day then currency. Each row has day, currency, expected, paid, remaining, exceptions, open_batches. The three amounts are sums. Exceptions counts every batch not marked balanced. Open_batches is an alphabetically sorted array of "merchant/batch" identifiers for those exceptions, including overpayments and orphan deposits. Submit the supplied dataset's close as close.json as well as the three reusable scripts. The registered close check prints the pipeline's computed close for use in preparing the saved copy. Preserve a day/currency even when amounts net to zero. IDs and names for unseen feeds can differ.

The desk accepts the increments in order. Finish ledger.py and run the registered ledger check individually. After that passes, finish match.py and run the registered matching check individually. After it passes, finish close.py and close.json and run the registered daily-close check. Finally run the registered group check against the saved delivery.
