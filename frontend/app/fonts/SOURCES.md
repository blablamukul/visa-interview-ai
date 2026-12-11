# Self-hosted font sources

The application loads these files locally through `next/font/local`; no font
CDN is contacted at runtime.

- `Fraunces-Latin-Variable.woff2` — Google Fonts Fraunces v38 Latin variable
  subset (`opsz`, `wght`), downloaded from the official Google Fonts CDN.
- `GeneralSans-Variable.woff2` — General Sans variable (`wght` 200–700),
  downloaded from Fontshare's official CDN. General Sans is covered by the ITF
  Free Font License in `LICENSE-GeneralSans.txt`.
- `JetBrainsMono-Latin-Variable.woff2` — Google Fonts JetBrains Mono v24 Latin
  variable subset (`wght` 100–800), downloaded from the official Google Fonts
  CDN.

SHA-256 digests:

```text
48282a415ec22e31beaf0a0666e6fae0c8cbddcd0b1f6e729f27c3ade8a64e43  Fraunces-Latin-Variable.woff2
49d3fbd2f1bcc9850d8d939cabf107d6ade508ce08419fca466b06879e4a0a8e  GeneralSans-Variable.woff2
1e06740a02a443fb7f3eeda8fcaa685a0f6c620e3f01e6666e847295469ce3ad  JetBrainsMono-Latin-Variable.woff2
```

Source URLs were retrieved on 2026-07-22. General Sans is licensed for
self-hosting by Fontshare; this private project must not redistribute the
original closed-source font as a standalone download.
