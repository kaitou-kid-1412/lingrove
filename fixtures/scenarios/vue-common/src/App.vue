<template>
  <el-config-provider>
    <header class="app-header">
      <h1>{{ $t("common.app.title") }}</h1>
      <nav>
        <a href="#">{{ dark ? "深色模式" : "浅色模式" }}</a>
        <span>共 {{ count }} 条记录</span>
      </nav>
      <!-- 负样本：组件注释不应被提取 -->
      <el-input placeholder="请输入搜索关键词" />
      <el-button title="刷新数据">刷新</el-button>
    </header>
  </el-config-provider>
</template>

<script setup lang="ts">
import { ref } from "vue";
import { useI18n } from "vue-i18n";

const { t } = useI18n();
const dark = ref(false);
const count = ref(2);
const toast = `已加载 ${count.value} 条`;
console.log("调试信息：App mounted");
</script>
