<template>
	<view class="grid" :style="{ '--cols': days }">
		<view class="cell head">节次</view>
		<view class="cell head" v-for="d in days" :key="'h' + d">周{{ weekCn(d) }}</view>
		<template v-for="p in periods" :key="'r' + p">
			<view class="cell period">第{{ p }}节</view>
			<view class="cell" v-for="d in days" :key="d + '-' + p">
				<view v-if="entryAt(d, p)" class="lesson">
					<text class="course">{{ entryAt(d, p).course_name }}</text>
					<text class="teacher">{{ showTeacher ? entryAt(d, p).class_name : entryAt(d, p).teacher_name }}</text>
				</view>
			</view>
		</template>
	</view>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
	entries: { type: Array, default: () => [] },
	settings: { type: Object, default: () => ({ days_per_week: 5, periods_per_day: 8 }) },
	// 教师视角时第二行显示班级名
	showTeacher: { type: Boolean, default: false },
})

const days = computed(() => props.settings.days_per_week || 5)
const periods = computed(() => props.settings.periods_per_day || 8)

const map = computed(() => {
	const m = {}
	for (const e of props.entries) m[`${e.day}-${e.period}`] = e
	return m
})

function entryAt(d, p) {
	return map.value[`${d}-${p}`]
}

function weekCn(d) {
	return '一二三四五六日'[d - 1] || d
}
</script>

<style scoped>
.grid {
	display: grid;
	grid-template-columns: 56rpx repeat(var(--cols, 6), 1fr);
	gap: 2rpx;
	background: #e5e6eb;
	border: 2rpx solid #e5e6eb;
	border-radius: 12rpx;
	overflow: hidden;
}
.cell {
	background: #fff;
	min-height: 88rpx;
	display: flex;
	align-items: center;
	justify-content: center;
	padding: 6rpx;
}
.head {
	min-height: 56rpx;
	background: #f2f3f5;
	font-size: 24rpx;
	font-weight: 600;
}
.period {
	background: #f2f3f5;
	font-size: 22rpx;
	color: #555;
}
.lesson {
	display: flex;
	flex-direction: column;
	align-items: center;
	gap: 2rpx;
}
.course {
	font-size: 26rpx;
	font-weight: 600;
	color: #1d2129;
}
.teacher {
	font-size: 22rpx;
	color: #86909c;
}
</style>
