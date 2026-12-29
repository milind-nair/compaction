# Working in this repo

## Releases

Every tag and every GitHub release must carry a changelog of what is going into that release.

- Before tagging, list the changes since the previous tag with `git log <previous tag>..origin/main`.
- Write the changelog for users of the plugin and the library. Say what was added, changed, fixed or
  removed, and call out anything that breaks existing use.
- Put it in the message of an annotated tag (`git tag -a v1.2.3 -F <file>`), and use the same text as
  the notes of the GitHub release.
- Pushing a `v*` tag publishes to PyPI at once, so finish the changelog before pushing the tag. Never
  move or recreate a tag that has been pushed.
