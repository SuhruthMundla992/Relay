# test_base_tracker.py

**Status:** MVP. Written; all 17 pass.

Uses a `FakeServer` that returns content by hash and counts calls, standing in for `api_client.py`.

## Cases covered
- **get / set:** a never-synced file has no base; set then get; bases survive a restart; set overwrites (state, not history); Windows paths.
- **Cache:** content comes from the cache with no network; a missing cache is fetched once, then cached; wrong content from the server is refused; a damaged cache is fetched again; no cache and no server is an error; asking for a file with no base is an error.
- **Pruning:** old contents are deleted; identical files share one cached copy, kept while any file needs it; remove deletes the base and its content, and is saved.
- **Startup scan:** finds new, changed and deleted files; after lost state, every file is new and nothing is lost; Windows paths.
