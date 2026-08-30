CI runs lint and the full test suite on Python 3.11, 3.12 and 3.13.

Nothing here needs a secret. The test suite runs entirely against the fixture
tenant, so a pull request from a fork gets the same signal as a push from the
maintainer.
