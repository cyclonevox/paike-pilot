<template>
	<view class="page">
		<view class="form">
			<picker :range="classes" range-key="name" @change="onClass">
				<view class="picker">{{ nameOf(classes, sel.class_id) || '选择班级' }} ▾</view>
			</picker>
			<picker :range="filteredCourses" range-key="label" :disabled="!sel.class_id"
				@change="onCourse">
				<view class="picker" :class="{ dim: !sel.class_id }">
					{{ courseLabel(sel.course_id) || (sel.class_id ? '选择课程（同年级）' : '请先选择班级') }} ▾
				</view>
			</picker>
			<picker :range="teachers" range-key="name" @change="(e) => (sel.teacher_id = teachers[e.detail.value].id)">
				<view class="picker">{{ nameOf(teachers, sel.teacher_id) || '选择老师' }} ▾</view>
			</picker>
			<view class="count-row">
				<text class="count-label">每周节数</text>
				<input v-model.number="sel.weekly_count" type="number" class="input count" />
			</view>
			<button class="btn primary" :disabled="!canAdd" @click="add">添加授课计划</button>
			<view v-if="sel.class_id && !filteredCourses.length" class="hint">
				该年级还没有课程，请先到「课程」页添加（年级需与班级一致）
			</view>
		</view>

		<view v-for="p in list" :key="p.id" class="row">
			<view>
				<text class="name">{{ p.class_name }} · {{ p.course_name }}</text>
				<text class="sub">{{ p.teacher_name }} · 每周 {{ p.weekly_count }} 节</text>
			</view>
			<text class="del" @click="remove(p)">删除</text>
		</view>
		<view v-if="!list.length" class="empty">还没有授课计划。排课前需要先告诉系统：每个班每门课每周几节、谁来教。同一老师可以教多门课。</view>
	</view>
</template>

<script setup>
import { ref, computed } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api, writeViaTool } from '@/api/client.js'

const list = ref([])
const classes = ref([])
const courses = ref([])
const teachers = ref([])
const sel = ref({ class_id: null, course_id: null, teacher_id: null, weekly_count: 4 })

const selectedClass = computed(() => classes.value.find((c) => c.id === sel.value.class_id))

const filteredCourses = computed(() => {
	const g = (selectedClass.value?.grade || '').trim()
	if (!g) return courses.value
	return courses.value.filter((c) => (c.grade || '').trim() === g)
})

const canAdd = computed(() =>
	sel.value.class_id && sel.value.course_id && sel.value.teacher_id && sel.value.weekly_count > 0)

onShow(load)

function nameOf(arr, id) {
	const x = arr.find((i) => i.id === id)
	return x ? x.name : ''
}

function courseLabel(id) {
	const x = courses.value.find((i) => i.id === id)
	return x ? (x.label || `${x.grade}·${x.name}`) : ''
}

function onClass(e) {
	sel.value.class_id = classes.value[e.detail.value].id
	sel.value.course_id = null
}

function onCourse(e) {
	const list = filteredCourses.value
	if (!list.length) return
	sel.value.course_id = list[e.detail.value].id
}

async function load() {
	try {
		const s = await api.summary()
		classes.value = s.classes
		courses.value = (s.courses || []).map((c) => ({
			...c,
			label: c.label || `${c.grade}·${c.name}`,
		}))
		teachers.value = s.teachers
		list.value = await api.listPlans()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function add() {
	try {
		await writeViaTool('upsert_plan', { ...sel.value })
		sel.value = { class_id: null, course_id: null, teacher_id: null, weekly_count: 4 }
		load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

function remove(p) {
	uni.showModal({
		title: '确认删除',
		content: `删除「${p.class_name}的${p.course_name}」授课计划？`,
		success: async (r) => {
			if (!r.confirm) return
			try {
				await writeViaTool('delete_plan', { id: p.id })
				load()
			} catch (e) {
				uni.showToast({ title: e.message, icon: 'none' })
			}
		},
	})
}
</script>

<style scoped>
.page { padding: 20rpx; }
.form { background: #fff; border-radius: 12rpx; padding: 20rpx; margin-bottom: 20rpx; }
.picker { background: #f2f3f5; border-radius: 8rpx; padding: 16rpx 20rpx; font-size: 27rpx; margin-bottom: 14rpx; }
.picker.dim { color: #86909c; }
.count-row { display: flex; align-items: center; gap: 16rpx; margin-bottom: 14rpx; }
.count-label { font-size: 27rpx; }
.input { background: #f2f3f5; border-radius: 8rpx; padding: 16rpx 20rpx; font-size: 27rpx; }
.count { width: 140rpx; }
.hint { font-size: 24rpx; color: #ad6800; margin-top: 8rpx; line-height: 1.5; }
.row {
	background: #fff; border-radius: 12rpx; padding: 24rpx; margin-bottom: 12rpx;
	display: flex; justify-content: space-between; align-items: center;
}
.name { font-size: 29rpx; font-weight: 600; display: block; }
.sub { font-size: 24rpx; color: #86909c; display: block; margin-top: 6rpx; }
.del { color: #cf1322; font-size: 26rpx; }
.empty { text-align: center; color: #86909c; margin-top: 60rpx; font-size: 26rpx; padding: 0 40rpx; line-height: 1.6; }
.primary { background: #2f6fed; color: #fff; font-size: 27rpx; }
</style>
