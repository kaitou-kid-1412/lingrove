<template>
  <span class="price">{{ text }}</span>
</template>

<script setup lang="ts">
import { computed } from "vue";

const props = defineProps<{ amount: number; currency: string }>();
const amount = props.amount.toFixed(2);
const text = computed(() => `金额：¥${amount} ${currencyName(props.currency)}`);
</script>

<script lang="ts">
// Two script blocks: the normal block holds module-level helpers.
export const currencyName = (code: string) => (code === "CNY" ? "元" : code);
export default { name: "PriceTag" };
</script>
