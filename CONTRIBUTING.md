# Contributing

PyNextCloud Sync is intentionally narrow: one account, one complete local mirror, and the official `nextcloudcmd` engine. Changes should preserve low idle CPU/RAM use and GNOME-native design.

Before submitting a change:

1. Run `python3 -m unittest discover -s tests -v`.
2. Run `python3 -m compileall -q src`.
3. Never put credentials in command arguments, configuration, tests, or logs.
4. Keep all user-visible source strings in English and wrap them for gettext.
5. Test synchronization behavior with the included fake `nextcloudcmd` before using a real account.


## GitHub releases

The GitHub Actions workflow runs the automated tests, compiles the translations,
and builds the Debian package and source archive. A push to a branch named
`release/<version>` publishes a release only after the build and tests pass,
with that exact commit as the release target. Other branches run the build
without publishing. The version in the branch name must match the application
and `version.json`.

Merge the release branch into `main` only after verifying the published release
and its assets. This keeps the update manifest used by installed clients from
announcing a mandatory update before its installable package is available.

An intentional hotfix keeping an already-published version requires a direct
child of the tagged release commit with the commit subject
`Reissue <version> from <full prior commit SHA>: <reason>`.
The workflow verifies that tag before replacing the four release assets, checks
their digests, and moves the tag with a lease. All other attempts to overwrite
a release are refused. Keep the previous build artifact available for rollback.
Clients already on that version must reinstall the refreshed package manually.
