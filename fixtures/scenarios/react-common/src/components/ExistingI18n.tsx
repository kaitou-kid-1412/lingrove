import React from "react";
import { useTranslation } from "react-i18next";

export function ExistingI18n() {
  const { t } = useTranslation();
  return (
    <div>
      <h3>{t("existing.title")}</h3>
      <p>已有国际化组件里的新增文案</p>
    </div>
  );
}
