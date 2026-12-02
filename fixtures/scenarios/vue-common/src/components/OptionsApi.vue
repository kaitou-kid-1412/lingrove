<template>
  <div class="options-api">
    <h2>{{ title }}</h2>
    <p>{{ description }}</p>
    <button @click="submit">{{ submitLabel }}</button>
  </div>
</template>

<script lang="ts">
import { defineComponent } from "vue";

export default defineComponent({
  data() {
    return {
      title: "选项式组件",
      description: "这里是一段说明文案",
      submitLabel: "提交保存",
    };
  },
  methods: {
    submit() {
      this.$message.success("保存成功");
    },
  },
});
</script>
