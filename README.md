# davidvyoral-reels

Temporary public hosting for Instagram trial reels.

Videos are uploaded to `reels/` and served via GitHub Pages at
`https://dejvikv-rgb.github.io/davidvyoral-reels/reels/<file>.mp4`
so the Instagram Graph API can fetch them before publishing.

**Files here are temporary.** A daily GitHub Action (`cleanup`) deletes every file in
`reels/` whose last commit is older than 3 days. Do not store anything here permanently.
