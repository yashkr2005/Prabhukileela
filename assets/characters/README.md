Canonical character looks (`<id>.jpg`). The pipeline creates each one the first time a
character is needed, after it passes the image check, and reuses it in every scene and
every video, so Hanuman ji, Shri Rama and the rest always look the same.

To use your own picture, save it here as `<id>` (for example `rama.jpg`; any case, and
JPG, PNG, WebP or AVIF). It is converted to `<id>.jpg` and never replaced by the
pipeline. Also make that character's description in `content/iconography.yaml` match it.
To get a new generated look instead, delete the image.

`looks.json` records which looks the pipeline made itself, with a fingerprint of each.
