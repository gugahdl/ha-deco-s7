# Brands submission (integration icon)

Home Assistant does **not** read the integration icon from this repo. The UI fetches it from
the official [`home-assistant/brands`](https://github.com/home-assistant/brands) repository by
domain. Until the icon is submitted there, the integration shows the generic "icon not
available" placeholder — this is **cosmetic only** and does not affect functionality.

The ready-to-submit files are in this folder:

```
brands/custom_integrations/deco_s7/
├── icon.png      (256×256)
└── icon@2x.png   (512×512)
```

## How to get the icon showing in Home Assistant

1. Fork [`home-assistant/brands`](https://github.com/home-assistant/brands).
2. Copy the `custom_integrations/deco_s7/` folder from here into the **root** of your brands
   fork (so the path becomes `custom_integrations/deco_s7/icon.png` and `icon@2x.png`).
3. Open a Pull Request to `home-assistant/brands`.
4. Their CI validates the images (square, exact sizes, PNG, trimmed, transparent corners — the
   provided files already meet this). Once merged, HA and HACS show the icon automatically.

Notes:
- `logo.png` / `logo@2x.png` are **optional** for integrations — `icon.png` is enough.
- This `brands/` folder is only a helper for that submission; it is **not** used by the
  integration or by HACS. You can delete it after the PR is merged.
