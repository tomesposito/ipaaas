# Errand maintainer workflow

For changes requested by the repository owner, finish the work through merge unless the owner asks to keep it local or stop for review.

- Before syncing, inspect the working tree and preserve local work. Include all completed changes for the task, including new files. Leave unrelated or unfinished work intact.
- Run the relevant checks, review the staged diff, and check for secrets and cross-platform path problems. Keep credentials, virtual environments, and generated packages out of Git.
- Commit on a review branch, integrate the latest default branch without rewriting history, push, and open a pull request. Merge after required checks and reviews pass. Respect branch protections.
- Fetch the merged result, fast-forward the local default branch, and verify that the working tree is clean and the work is on the remote default branch. Report any remaining changes or blockers.

Deployment is a separate action. The owner's AWS deployment uses the serverless backend only.
