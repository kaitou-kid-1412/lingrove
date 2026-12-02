# Framework skill: React + react-i18next (loaded on demand by the planning agent)

## Detection signals
- `package.json` has `react` (or `next`) and no `react-i18next` yet.
- Components live under `src/` as `.tsx` / `.jsx`.

## Conventions this platform applies
- Library: `react-i18next` (hook `useTranslation`).
- Locale files: `src/locales/<lang>.json`, flat dot-notation keys (`pages.login.submit`).
- Source language: `zh-CN`; default target: `en-US`.

## Rewrite rules (deterministic, AST-based)
- JSX text node containing CJK -> `{t('key')}`.
- JSX attribute string -> `attr={t('key')}`.
- Template literal -> `t('key', { var })`, placeholders become `{{var}}` in locale text.
- Plain string literal -> `t('key')`.
- Component without a hook gets `const { t } = useTranslation();` inserted; expression-bodied
  arrows are converted to block bodies with an explicit `return`.

## What must NOT be internationalised
- `console.*` / `logger.*` output, code comments, test fixtures, regexes, SQL, internal enum
  values, `className` / `id` / `key` / `data-*` attributes.

## Pitfalls
- Bean-validation-style constant strings do not exist in React; skip.
- `alt` on images IS user-facing (screen readers); keep it translatable unless it is decorative.
- Curly-brace interpolation inside JSX text (`用户名: {name}`) is a sibling expression node; only
  the text node is replaced.
