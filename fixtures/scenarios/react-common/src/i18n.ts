import i18next from "i18next";

export const i18n = i18next.createInstance();
void i18n.init({
  lng: "zh-CN",
  fallbackLng: "zh-CN",
  resources: { "zh-CN": { translation: {} }, "en-US": { translation: {} } },
});

export default i18n;
