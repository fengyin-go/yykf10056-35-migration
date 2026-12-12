<template>
  <section class="deploy-banner" :class="status?.role === 'active' ? 'is-active' : 'is-standby'" data-testid="deploy-banner">
    <template v-if="status">
      <div class="deploy-main">
        <span class="deploy-dot" :class="status.role === 'active' ? 'dot-active' : 'dot-standby'" />
        <strong>{{ status.role === 'active' ? '当前为接收写入的主实例' : '当前为只读备用实例，仍须等切换完成' }}</strong>
        <span class="deploy-node">本节点：{{ status.node_name }}（{{ status.node_id }}）</span>
      </div>
      <div class="deploy-meta">
        <span v-if="status.active" data-testid="deploy-active-url">
          实际办理地址：{{ status.active.base_url }}
        </span>
        <span v-else>当前没有可用主实例，写入暂不可用</span>
        <span>排队提交：{{ status.queued_outbox }} 笔</span>
        <span>数据库：{{ status.db_path }}</span>
        <button class="btn small ghost" type="button" @click="refresh">刷新核验联</button>
      </div>
    </template>
    <p v-else-if="error" class="deploy-error" role="alert">部署核验联暂时不可读：{{ error }}</p>
    <p v-else class="deploy-loading">正在读取部署核验联…</p>
  </section>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'

import { fetchDeploymentStatus, type DeploymentStatus } from '@/api/deployment'

const status = ref<DeploymentStatus | null>(null)
const error = ref('')
let timer: number | undefined

async function refresh() {
  try {
    status.value = await fetchDeploymentStatus()
    error.value = ''
  } catch (e) {
    error.value = e instanceof Error ? e.message : '读取失败'
  }
}

onMounted(() => {
  void refresh()
  // 滚动切换期间持续轮询，页面能明确看到角色何时翻转、是否仍须等切换。
  timer = window.setInterval(refresh, 4000)
})

onUnmounted(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<style scoped>
.deploy-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 8px;
  border: 1px solid;
  margin-bottom: 16px;
  font-size: 14px;
}
.deploy-banner.is-active {
  background: #edf7ee;
  border-color: #7bbf86;
}
.deploy-banner.is-standby {
  background: #fff6e8;
  border-color: #e0a458;
}
.deploy-main {
  display: flex;
  align-items: center;
  gap: 10px;
}
.deploy-meta {
  display: flex;
  align-items: center;
  gap: 14px;
  color: #555;
  flex-wrap: wrap;
}
.deploy-node {
  color: #666;
}
.deploy-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  display: inline-block;
}
.dot-active {
  background: #2e9e4f;
}
.dot-standby {
  background: #d9822b;
}
.deploy-error {
  color: #b3261e;
}
</style>
