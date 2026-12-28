# GitHub markers on closed issues (C-01, issue #38)

## Findings before changes

At `12c85a9`, `github_page` sent only page size and number. GitHub defaults to open issues. Closing an issue could hide its creation marker and exclude its comments from the cross-issue search. One correction is that a same-issue comment replay already fetched the target's comments directly. The missing check was reuse of that key on another issue.

The recording double returned every state and had its own marker ledger for both POST routes. Either behavior could mask the defect in a test that only counted effects. The original conformance case left every issue open. The five-field issue validator would reject a pull request carrying GitHub's extra field, and the double had no example of one. The broker validates write inputs and expects a JSON object in reply. The reduced rows, declared total and modeled continuation are local conventions.

**Verification** · verified against a local double built from the vendor's published API — live interoperability untested. Only synthetic data and loopback fixtures are in scope. The disposable repository check remains gated under #24.
