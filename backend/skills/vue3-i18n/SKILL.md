# Framework skill: Vue 2/3 SFC + vue-i18n (loaded on demand by the planning agent)

## Detection signals
- `package.json` has `vue` (2 or 3) or `nuxt`; `.vue` single-file components exist.
- `vue-i18n` already installed (`legacy: false` => `$t` in templates, `useI18n()` in setup).

## Conventions
- Library: `vue-i18n@9`. Locale files: `src/locales/<lang>.json` (flat dotted keys).
- Source language: `zh-CN`. Key style: `<file-stem>.<hash>` from the classifier.

## Rewrite rules (deterministic, byte-offset based)
- Template text node -> `{{ $t('key') }}`; `共 {{ total }} 条` -> `{{ $t('key', { total: total }) }}`.
- Static attribute -> `:placeholder="$t('key')"` (quotes kept, `:` prefix added).
- Bound attribute / mustache ternary -> `:label="cond ? $t('a') : $t('b')"`.
- `<script setup>` string -> `t('key')`; inject `import { useI18n } from "vue-i18n"` and
  `const { t } = useI18n();` right after the last import (only when not already present).
- Options API `<script>` (no `setup`): strings inside `export default {}` -> `this.$t('key')`.
- Template literal -> `t('key', { n })`; non-identifier expressions keep their source form:
  `` `共${filtered.length}条` `` -> `t('key', { filtered_length: filtered.length })`.

## Known limitations (classify as need_i18n=false with a reason)
- Module-level strings outside `export default` (no component instance): need `i18n.global.t`,
  not injected automatically.
- Plain `.ts` / `.js` files are not scanned by the Vue scanner.
- `style` blocks are never touched.

## Pitfalls
- Never rewrite `<script>` strings at module evaluation time with `this.$t` (undefined `this`).
- Vue 2 uses `vue-i18n@8`: same `this.$t` in Options API; `<script setup>` does not exist.
- Mustache values inside static attributes are not supported by Vue (use `:attr`).
