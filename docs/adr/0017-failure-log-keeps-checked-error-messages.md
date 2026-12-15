# The Failure log keeps error messages only after they are checked

ADR 0016 keeps **Insights** to metadata so that nothing a **Task** holds can leak. An **Admin** or **Owner** still needs to see why something failed, and a kind such as `http_401` is not always enough. The **Failure log** therefore keeps the real error message of a failed call or **Task**, grouped by what failed and how often, for 30 days, in its own store on the **Host**.

A message is kept only after two checks. A local filter, always run and tested, removes tokens, keys, emails, URLs' paths and queries, file paths, IP addresses, repository names and long random strings. Then a short model check asks the **Owner**'s own **Provider** (for a failure with no **Task**, the **Admin**'s own) to remove anything personal or sensitive that is left. The model only ever sees text the filter has already cleaned. If the check cannot run, errs or answers oddly, only the error kind is kept; an unchecked message is never stored. Groups are checked once each, at most 20 an hour.

The messages stay on the **Host**. Grafana Cloud (OTLP) receives counters and structured log fields (time, integration, operation, kind, status) with no message text. Rejected: sending all messages to Grafana (a third party holds our errors), and trusting the model alone (it can miss things, and it would see the raw text).
