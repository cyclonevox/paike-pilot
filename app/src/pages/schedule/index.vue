<template>
	<view class="page">
		<view class="toolbar">
			<picker :range="targets" range-key="name" @change="onTarget">
				<view class="picker">{{ current ? current.name : '选择班级/老师' }} ▾</view>
			</picker>
			<button class="btn small" @click="switchMode">{{ mode === 'class' ? '切到老师' : '切到班级' }}</button>
			<button class="btn small primary" :disabled="running" @click="run">{{ running ? '排课中…' : '重新排课' }}</button>
			<button class="btn small" @click="doExport">导出</button>
			<button class="btn small" :disabled="!runs.length" @click="toggleHistory">
				{{ showHistory ? '收起版本' : '历史版本' }}{{ runs.length ? ` (${runs.length})` : '' }}
			</button>
		</view>

		<view v-if="showHistory" class="history">
			<view class="history-tip">回退只切换课表结果，不改动约束/计划。若之后改过锁定约束，该版可能不一致，可再重排。</view>
			<view v-for="r in runs" :key="r.run_id" class="history-row" @click="onRevert(r)">
				<view class="history-main">
					<text class="history-time">{{ formatRun(r) }}</text>
					<text class="history-meta">已排 {{ r.placed }} · 未排 {{ r.unplaced_count }}</text>
				</view>
				<text v-if="r.is_current" class="badge">当前</text>
				<text v-else class="link">切回</text>
			</view>
			<view v-if="!runs.length" class="history-empty">还没有历史版本，先点「重新排课」</view>
		</view>

		<view v-if="currentRunId" class="run-id">当前版本：{{ currentRunId }}</view>

		<view v-if="unplaced.length" class="warn">
			<view v-for="u in unplaced" :key="u.id">
				⚠ {{ u.class_name }}的{{ u.course_name }} 差 {{ u.missing }} 节未排上：{{ u.reason }}
			</view>
		</view>

		<view v-if="!current" class="empty">
			<text>还没有班级/老师，请先到「数据」页录入</text>
			<button class="btn primary goto" @click="goData">去数据页</button>
		</view>

		<TimetableGrid v-if="current" :entries="entries" :settings="settings" :show-teacher="mode === 'teacher'" />
		<view v-if="current && !entries.length" class="empty">暂无课表，请点「重新排课」生成</view>
	</view>
</template>

<script setup>
import { ref, computed } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api, exportUrl } from '@/api/client.js'
import TimetableGrid from '@/components/TimetableGrid.vue'

const mode = ref('class') // class | teacher
const classes = ref([])
const teachers = ref([])
const current = ref(null)
const entries = ref([])
const settings = ref({ days_per_week: 5, periods_per_day: 8 })
const unplaced = ref([])
const running = ref(false)
const runs = ref([])
const showHistory = ref(false)
const currentRunId = ref(null)

const targets = computed(() => (mode.value === 'class' ? classes.value : teachers.value))

onShow(async () => {
	try {
		const s = await api.summary()
		classes.value = s.classes
		teachers.value = s.teachers
		settings.value = s.settings
		if (!current.value && targets.value.length) current.value = targets.value[0]
		await refreshRuns()
		if (current.value) await load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
})

function formatRun(r) {
	const t = (r.created_at || '').replace('T', ' ').slice(0, 19)
	return t || r.run_id
}

function toggleHistory() {
	showHistory.value = !showHistory.value
	if (showHistory.value) refreshRuns()
}

async function refreshRuns() {
	try {
		runs.value = await api.listScheduleRuns()
		const cur = runs.value.find((x) => x.is_current)
		currentRunId.value = cur ? cur.run_id : null
	} catch (_) {
		runs.value = []
	}
}

function onTarget(e) {
	current.value = targets.value[e.detail.value]
	load()
}

function switchMode() {
	mode.value = mode.value === 'class' ? 'teacher' : 'class'
	current.value = targets.value[0] || null
	if (current.value) load()
}

async function load() {
	const param = mode.value === 'class' ? `class_id=${current.value.id}` : `teacher_id=${current.value.id}`
	try {
		const data = await api.getSchedule(param)
		entries.value = data.entries
		settings.value = data.settings
		unplaced.value = data.unplaced
		currentRunId.value = data.run_id || null
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function run() {
	running.value = true
	try {
		const r = await api.runSchedule()
		uni.showToast({ title: `已排 ${r.placed} 节${r.unplaced_count ? `，${r.unplaced_count} 节未排上` : ''}`, icon: 'none' })
		await refreshRuns()
		if (current.value) await load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	} finally {
		running.value = false
	}
}

function onRevert(r) {
	if (r.is_current) return
	uni.showModal({
		title: '回退课表版本',
		content: `切回 ${formatRun(r)}（已排 ${r.placed}）？只改课表，不改约束；若约束已变，建议之后再重排。`,
		success: async (res) => {
			if (!res.confirm) return
			try {
				await api.revertSchedule(r.run_id)
				uni.showToast({ title: '已切回该版课表', icon: 'none' })
				await refreshRuns()
				if (current.value) await load()
			} catch (e) {
				uni.showToast({ title: e.message, icon: 'none' })
			}
		},
	})
}

function goData() {
	uni.switchTab({ url: '/pages/data/index' })
}

function doExport() {
	// #ifdef H5
	window.open(exportUrl(), '_blank')
	// #endif
	// #ifndef H5
	uni.setClipboardData({ data: exportUrl() })
	uni.showToast({ title: '下载链接已复制，可粘贴到浏览器或微信群', icon: 'none' })
	// #endif
}
</script>

<style scoped>
.page { padding: 20rpx; }
.toolbar { display: flex; gap: 12rpx; align-items: center; margin-bottom: 16rpx; flex-wrap: wrap; }
.picker { background: #fff; padding: 14rpx 24rpx; border-radius: 10rpx; font-size: 28rpx; }
.btn { font-size: 26rpx; }
.small { padding: 0 24rpx; height: 64rpx; line-height: 64rpx; }
.primary { background: #2f6fed; color: #fff; }
.history {
	background: #fff; border-radius: 12rpx; padding: 16rpx 20rpx; margin-bottom: 16rpx;
}
.history-tip { font-size: 22rpx; color: #86909c; line-height: 1.5; margin-bottom: 12rpx; }
.history-row {
	display: flex; align-items: center; justify-content: space-between;
	padding: 14rpx 0; border-top: 2rpx solid #f2f3f5;
}
.history-main { flex: 1; min-width: 0; }
.history-time { display: block; font-size: 26rpx; color: #1d2129; }
.history-meta { display: block; font-size: 22rpx; color: #86909c; margin-top: 4rpx; }
.badge { font-size: 22rpx; color: #389e0d; flex-shrink: 0; }
.link { font-size: 26rpx; color: #2f6fed; flex-shrink: 0; }
.history-empty { font-size: 24rpx; color: #86909c; padding: 12rpx 0; }
.run-id { font-size: 22rpx; color: #c9cdd4; margin-bottom: 12rpx; word-break: break-all; }
.warn { background: #fff7e6; color: #ad6800; padding: 16rpx; border-radius: 10rpx; font-size: 24rpx; margin-bottom: 16rpx; }
.empty { text-align: center; color: #86909c; margin-top: 60rpx; font-size: 26rpx; line-height: 1.8; }
.goto { margin-top: 24rpx; font-size: 28rpx; }
</style>
