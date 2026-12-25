# Security

## What counts

- A term, an allow rule or a line of a scanned file that shows in any output: a printed line, the alert file, `status.json`, an error message.
- A failure that ends as a clean result: exit code 0 when the list or the content could not be read.
- A commit or a staged file that the README says is scanned and is not. The cases the tool does not cover are listed under "Limits" in the [README](README.md); those are not reports.

## How to report

Do not put the detail in a public issue.

If the Security tab of this repo shows "Report a vulnerability", use it. If it does not, open an issue that says only that you have a security report, with no detail, and wait for a private channel.

Never send a real term list, a real client name or a real hostname. Rebuild the case with invented terms, as the tests do.

## Versions

There are no releases. A fix lands on `main`.
