<template>
  <el-config-provider :locale="zhCn">
    <header class="app-header">
      <h1>{{ $t("common.app.title") }}</h1>
      <nav>
        <router-link to="/users">{{ navText }}</router-link>
        <a href="#" @click.prevent="toggle">{{ dark ? "深色模式" : "浅色模式" }}</a>
      </nav>
    </header>
    <router-view />
  </el-config-provider>
</template>

<script setup lang="ts">
import { ref } from "vue";
import { useI18n } from "vue-i18n";

// Already uses i18n: the rewriter must NOT inject a second `useI18n` here.
const { t } = useI18n();
const dark = ref(false);
const navText = t("common.nav.users");
function toggle() {
  dark.value = !dark.value;
}
</script>
