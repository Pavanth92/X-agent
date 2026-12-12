# Vendored third-party files

| File | Source | Version | Verification | SHA-256 of vendored file |
|---|---|---|---|---|
| `src/lgo/api/static/vendor/htmx.min.js` | npm registry tarball `htmx.org-2.0.4.tgz` (`package/dist/htmx.min.js`) | 2.0.4 | Tarball SHA-512 matched npm `dist.integrity` on 2026-12-01 | `E209DDA5C8235479F3166DEFC7750E1DBCD5A5C1808B7792FC2E6733768FB447` |

HTMX is configured with `allowEval: false` and `includeIndicatorStyles: false` (meta tag in `base.html`) so it never evaluates code and needs no inline styles under the CSP.
