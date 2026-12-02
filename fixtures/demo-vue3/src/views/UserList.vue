<template>
  <div class="user-list">
    <el-card>
      <template #header>
        <!-- 负样本：组件注释 -->
        <div class="header">
          <span>{{ title }}</span>
          <el-button type="primary" @click="openCreate">{{ isCreating ? "取消" : "新建用户" }}</el-button>
        </div>
      </template>

      <el-input v-model="keyword" placeholder="请输入用户名" clearable style="width: 240px" />
      <el-table :data="filtered" border>
        <el-table-column prop="name" label="姓名" width="140" />
        <el-table-column prop="email" label="邮箱" />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <StatusBadge :status="row.status" />
          </template>
        </el-table-column>
        <el-table-column :label="isCreating ? '编辑中' : '操作'" width="160">
          <template #default="{ row }">
            <el-button link type="primary" @click="edit(row)">编辑</el-button>
            <el-button link type="danger" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无数据" />
        </template>
      </el-table>

      <p class="summary">共 {{ filtered.length }} 条记录</p>
      <p class="summary">{{ status === "ok" ? "加载完成" : "加载中" }}</p>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import StatusBadge from "@/components/StatusBadge.vue";

interface User {
  id: number;
  name: string;
  email: string;
  status: "ok" | "disabled";
}

const defaultTitle = "用户列表";
const title = ref(defaultTitle);
const keyword = ref("");
const isCreating = ref(false);
const status = ref("loading");
const count = 0;
const summary = `共${count}条`;

const users = ref<User[]>([]);
const filtered = computed(() => users.value.filter((u) => u.name.includes(keyword.value)));

function openCreate() {
  isCreating.value = !isCreating.value;
}

function edit(row: User) {
  ElMessage.info(`正在编辑 ${row.name}`);
}

async function remove(row: User) {
  await ElMessageBox.confirm(`确定删除 ${row.name} 吗？`, "警告", { type: "warning" });
  users.value = users.value.filter((u) => u.id !== row.id);
  console.log("removed user", row.id); // 负样本：开发者日志
}
</script>
