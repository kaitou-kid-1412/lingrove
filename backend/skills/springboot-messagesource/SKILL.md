# Framework skill: Spring Boot + MessageSource (loaded on demand by the planning agent)

## Detection signals
- `pom.xml` / `build.gradle` present; sources under `src/main/java`.
- A helper class `I18nUtils` (any package) is detected automatically and its import line is
  added to the plan; otherwise the rewriter falls back to `com.example.common.util.I18nUtils`.

## Conventions
- Library: Spring `MessageSource` (`ResourceBundleMessageSource`, basename `i18n/messages`,
  UTF-8). Locale files: `src/main/resources/i18n/messages_<lang>.properties` (Java locale
  naming: `zh_CN`, `en_US`). Source language: `zh-CN`.
- Bean Validation resolves `"{key}"` from `ValidationMessages_<lang>.properties` in the same
  directory (Hibernate Validator's default bundle, NOT the application MessageSource).

## Rewrite rules (deterministic, byte-offset based)
- Business string -> `I18nUtils.getMessage("key")`; import injected after `package` (once per
  file; skipped when the helper is in the same package).
- `String.format("共 %d 条", n)` (whole call) -> `I18nUtils.getMessage("key", n)`; positional
  placeholders `{{0}}` are written to properties as MessageFormat `{0}`.
- `@NotBlank(message = "用户名不能为空")` -> `@NotBlank(message = "{key}")` + entry in
  `ValidationMessages*.properties`.
- String concatenation is rewritten per literal (`"共" + n` -> `getMessage("a") + n`).

## Never rewrite (classify as need_i18n=false)
- `log.*` / `System.out.*` arguments, comments / Javadoc, test sources.
- `switch` case labels (must stay compile-time constants; the scanner skips them entirely).
- Annotation values other than validation `message` (`@Operation(summary=...)`,
  `@ApiModelProperty(...)`, `@RequestMapping("/路径")`).

## Pitfalls (classic episodic-memory case)
- `@NotBlank(message = "...")` requires a compile-time constant: `I18nUtils.getMessage(...)`
  is NOT allowed there (`attribute value must be constant`). Use `message = "{key}"`.
- `static final String X = I18nUtils.getMessage("k")` compiles but is frozen at class
  initialisation (locale of the first request); prefer lazy lookups in code review.
- MessageFormat treats a lone `'` as an escape; `''` is required for a literal quote.
