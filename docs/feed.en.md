# Own opkg feed (experimental)

[Polski](feed.md) | English

PLMaker can be updated through **Menu → Setup → Software update** (in Polish „Aktualizacja
oprogramowania”), like the packages from the OpenATV feeds.

## How it works

1. `release.yml` publishes a release with the `.ipk` and `SHA256SUMS`.
2. `feed.yml` runs after the "Release" workflow finishes, after a release published by hand, or by
   hand (Actions → Feed → Run workflow, with an optional tag). It downloads the `.ipk` from the release
   and checks it against `SHA256SUMS`. If the release has no assets, it builds the package from the tag.
   Then it generates the feed and publishes it on GitHub Pages:
   <https://grabowski98.github.io/PLMaker/feed>.
3. On the receiver, the file `/etc/opkg/plmaker-feed.conf` contains
   `src/gz plmaker https://grabowski98.github.io/PLMaker/feed`. `opkg update` downloads
   `Packages.gz`, and `opkg upgrade` installs a newer version.

Test versions (pre-releases) **do not go** into the feed. You get them only through the built-in
updater.

## Feed on your computer

```
python packaging/build_ipk.py
python packaging/make_feed.py --out packaging/dist/feed --stamps packaging/dist/enigma2-plugin-extensions-plmaker_*_all.ipk
```

Result: `Packages`, `Packages.gz`, `Packages.stamps`, a copy of the `.ipk`, `plmaker-feed.conf`,
`index.html`. `make_feed.py` checks its own output: required fields, the format of the sums, size,
MD5 and SHA-256 of the files. It also checks that the file name matches `control`.

## On the receiver

- **Switch in the settings** (key `feed_enabled`, label „Aktualizacje przez menedżer pakietów”, updates
  through the package manager): `feed.apply_setting(True/False)` writes or removes the `.conf` file.
  Removing the file does not uninstall PLMaker. Uninstalling the package (`opkg remove`) also removes
  the `.conf`, so that no package source is left without the plugin.
- **By hand:**
  `wget -O /etc/opkg/plmaker-feed.conf https://grabowski98.github.io/PLMaker/feed/plmaker-feed.conf && opkg update`

## For the owner (once)

1. **Settings → Pages → Build and deployment → Source: "GitHub Actions".** Without this,
   `deploy-pages` fails.
2. A deployment from `feed.yml` **replaces the whole Pages site** of the repository. If Pages also has
   other content, it has to be added to the `site/` folder in the workflow.
3. First feed: Actions → Feed → Run workflow (empty tag field = the latest stable release).
4. Check on the receiver that `opkg update` downloads the feed over **HTTPS**. opkg in OpenATV 7.5 uses
   libcurl. If there is an SSL error, check the receiver's date and time and the `ca-certificates`
   package.

## Notes

- `Architecture: all`, so the feed fits every receiver (opkg in OpenATV has the architecture `all`).
- The feed and the built-in GitHub updater can work side by side, because both install the same
  package.
- The built-in updater backs up `/etc/enigma2` before installing. An update through opkg does not make
  this full backup, but the package's `preinst` always backs up the PLMaker settings
  (`/etc/enigma2/plmaker`, the last 5 copies in `/etc/enigma2/plmaker/backup/przed-instalacja-*`).
  `preinst` cleans `*.pyc` and `__pycache__` in both cases.
- Experimental builds have a version with a tilde (for example `2.1.0~exp1`). For opkg and the built-in
  updater this is lower than `2.1.0` but higher than the 2.0.x releases. Only stable releases go into
  the feed.
- After an update, OpenATV offers a GUI restart. On an H11.S a GUI restart alone freezes the receiver,
  so restart **the whole receiver**.
