<template>
  <span class="badge" :class="status">{{ label }}</span>
</template>

<!-- Options API component (Vue 2 / Vue 3 style): strings become `this.$t(...)` -->
<script lang="ts">
export default {
  name: "StatusBadge",
  props: {
    status: { type: String, default: "ok" },
  },
  computed: {
    label(): string {
      return this.status === "ok" ? "正常" : "已禁用";
    },
  },
};
</script>
