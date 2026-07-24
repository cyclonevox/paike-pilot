<template>
	<view class="page">
		<view class="card">
			<view class="card-title">后端服务</view>
			<input v-model="base" class="input" placeholder="留空=同源 /api；或 http://192.168.x.x:8000" />
			<view class="btn-row">
				<button class="btn primary small" @click="saveBase">保存地址</button>
				<button class="btn small" @click="useLanBackend">填局域网</button>
				<button class="btn small" @click="check">测试连接</button>
			</view>
			<view class="resolved">实际请求：{{ resolved }}</view>
			<view class="status" :class="statusOk ? 'ok' : ''">{{ status }}</view>
			<view class="tip">手机请用电脑的局域网地址打开 H5（如 http://192.168.x.x:5173），地址栏留空走同源反代。不要填 localhost——在手机上会指到手机自己。大模型凭据在后端，不会暴露到前端。</view>
		</view>

		<view class="card">
			<view class="card-title">排课时间结构</view>
			<view class="field"><text>每周上课天数</text><input v-model.number="s.days_per_week" type="number" class="input num" /></view>
			<view class="field"><text>每天节数</text><input v-model.number="s.periods_per_day" type="number" class="input num" /></view>
			<view class="field"><text>上午节数</text><input v-model.number="s.morning_periods" type="number" class="input num" /></view>
			<button class="btn primary small" @click="saveSettings">保存</button>
			<view class="tip">「上午节数」用于把对话里的“下午”映射为具体节次。修改后需重新排课。</view>
		</view>
	</view>
</template>

<script setup>
import { ref } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api, getBase, setBase, describeBase } from '@/api/client.js'

const base = ref('')
const resolved = ref('')
const s = ref({ days_per_week: 5, periods_per_day: 8, morning_periods: 4 })
const status = ref('未测试')
const statusOk = ref(false)

function refreshResolved() {
	resolved.value = describeBase()
}

onShow(async () => {
	base.value = getBase()
	refreshResolved()
	try {
		s.value = await api.getSettings()
	} catch (e) {
		// 后端未连接时保持默认展示
	}
})

function saveBase() {
	setBase(base.value.trim())
	base.value = getBase()
	refreshResolved()
	uni.showToast({ title: '已保存', icon: 'none' })
}

function useLanBackend() {
	// #ifdef H5
	if (typeof window !== 'undefined' && window.location.hostname) {
		const host = window.location.hostname
		if (host === 'localhost' || host === '127.0.0.1') {
			uni.showToast({ title: '请用局域网 IP 打开本页后再点', icon: 'none' })
			return
		}
		base.value = `http://${host}:8000`
		saveBase()
		return
	}
	// #endif
	uni.showToast({ title: '仅 H5 可用', icon: 'none' })
}

async function check() {
	refreshResolved()
	try {
		const h = await api.health()
		s.value = await api.getSettings()
		const llm = h.llm || {}
		status.value = llm.provider && llm.provider !== 'none'
			? `连接正常 ✓（大模型：${llm.provider} · ${llm.model}）`
			: '连接正常 ✓（⚠ 大模型未配置，对话排课不可用）'
		statusOk.value = true
	} catch (e) {
		status.value = `连接失败：${e.message}`
		statusOk.value = false
	}
}

async function saveSettings() {
	try {
		s.value = await api.putSettings(s.value)
		uni.showToast({ title: '已保存', icon: 'none' })
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}
</script>

<style scoped>
.page { padding: 20rpx; }
.card { background: #fff; border-radius: 12rpx; padding: 24rpx; margin-bottom: 20rpx; }
.card-title { font-size: 30rpx; font-weight: 600; margin-bottom: 16rpx; }
.input { background: #f2f3f5; border-radius: 8rpx; padding: 16rpx 20rpx; font-size: 27rpx; margin-bottom: 14rpx; }
.num { width: 160rpx; margin-bottom: 0; }
.field { display: flex; align-items: center; justify-content: space-between; margin-bottom: 14rpx; font-size: 27rpx; }
.btn-row { display: flex; gap: 16rpx; }
.small { padding: 0 28rpx; height: 60rpx; line-height: 60rpx; font-size: 26rpx; }
.primary { background: #2f6fed; color: #fff; }
.resolved { margin-top: 12rpx; font-size: 24rpx; color: #4e5969; word-break: break-all; }
.status { margin-top: 10rpx; font-size: 25rpx; color: #cf1322; }
.status.ok { color: #389e0d; }
.tip { font-size: 23rpx; color: #86909c; margin-top: 14rpx; line-height: 1.7; }
</style>
