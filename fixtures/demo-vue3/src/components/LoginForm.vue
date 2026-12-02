<template>
  <el-form :model="form" :rules="rules" label-width="90px" class="login-form">
    <h2 class="title">用户登录</h2>
    <el-form-item label="用户名" prop="username">
      <el-input v-model="form.username" placeholder="请输入用户名" />
    </el-form-item>
    <el-form-item label="密码" prop="password">
      <el-input v-model="form.password" type="password" placeholder="请输入密码" show-password />
    </el-form-item>
    <el-form-item>
      <el-button type="primary" :loading="loading" @click="submit">{{ loading ? "登录中..." : "登录" }}</el-button>
      <a class="link" href="/forgot">忘记密码？</a>
    </el-form-item>
  </el-form>
</template>

<script setup lang="ts">
import { reactive, ref } from "vue";
import { ElMessage } from "element-plus";

const emit = defineEmits<{ (e: "success", token: string): void }>();

const loading = ref(false);
const form = reactive({ username: "", password: "" });

const rules = {
  username: [{ required: true, message: "请输入用户名", trigger: "blur" }],
  password: [{ required: true, message: "请输入密码", trigger: "blur" }],
};

async function submit() {
  if (!form.username) {
    ElMessage.error("请输入用户名");
    return;
  }
  loading.value = true;
  try {
    const res = await fetch("/api/login", { method: "POST", body: JSON.stringify(form) });
    if (!res.ok) {
      // 负样本：错误日志
      console.error("登录失败", res.status);
      ElMessage.error("用户名或密码错误");
      return;
    }
    emit("success", (await res.json()).token as string);
  } finally {
    loading.value = false;
  }
}
</script>
