# Contributing (proposed)
1. Read the README and reproduce the issue locally. Comment on an open issue before larger changes so we can coordinate.
2. Fork, use a focused branch, and make small understandable commits. Add a failing-then-passing test or explain why no test is appropriate.
3. Install the test extra and run python -m unittest discover -s tests -v. Never contact live targets in CI/tests. Frontend work also needs npm ci, npm run build and packaged asset consistency.
4. Open a focused pull request with the problem, approach, test results and limitations. Disclose meaningful AI tool use and review all generated code. Do not paste credentials, customer data, or raw logs.
5. Maintain existing URL safety, localhost binding, bounded requests and simulated dashboard behavior. Discuss any policy changes separately.
Respect other contributors. No promise of review timeline. Original code is MIT licensed. By contributing, you agree that your original contribution may be distributed under the project license. Third-party content must retain its own notices.
