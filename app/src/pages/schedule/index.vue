<template>
	<view class="page">
		<view class="toolbar">
			<picker :range="targets" range-key="name" @change="onTarget">
				<view class="picker">{{ current ? current.name : '选择班级/老师' }} ▾</view>
			</picker>
			<button class="btn small" @click="switchMode">{{ mode === 'class' ? '切到老师' : '切到班级' }}</button>
			<button class="btn small primary" :disabled="running" @click="run">{{ running ? '排课中…' : '重新排课' }}</button>
			<button class="btn small" @click="doExport">导出</button>
		</view>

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

const targets = computed(() => (mode.value === 'class' ? classes.value : teachers.value))

onShow(async () => {
	try {
		const s = await api.summary()
		classes.value = s.classes
		teachers.value = s.teachers
		settings.value = s.settings
		if (!current.value && targets.value.length) current.value = targets.value[0]
		if (current.value) load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
})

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
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function run() {
	running.value = true
	try {
		const r = await api.runSchedule()
		uni.showToast({ title: `已排 ${r.placed} 节${r.unplaced_count ? `，${r.unplaced_count} 节未排上` : ''}`, icon: 'none' })
		if (current.value) load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	} finally {
		running.value = false
	}
}

function goData() {
	uni.switchTab({ url: '/pages/data/index' })
}

function doExport() {
	// H5 直接下载；小程序/App 打开下载链接（可复制转发微信群）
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
.warn { background: #fff7e6; color: #ad6800; padding: 16rpx; border-radius: 10rpx; font-size: 24rpx; margin-bottom: 16rpx; }
.empty { text-align: center; color: #86909c; margin-top: 60rpx; font-size: 26rpx; line-height: 1.8; }
.goto { margin-top: 24rpx; font-size: 28rpx; }
</style>
