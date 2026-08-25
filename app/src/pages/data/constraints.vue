<template>
	<view class="page">
		<!-- 手工新增约束：类型来自 catalog；同堂/互斥为多选老师 -->
		<view class="form">
			<picker :range="typeOptions" range-key="label" @change="onType">
				<view class="picker">{{ typeOptions[ti]?.label || '选择类型' }} ▾</view>
			</picker>

			<picker v-if="needTeacher" :range="teachers" range-key="name" @change="(e) => (form.teacher_id = teachers[e.detail.value].id)">
				<view class="picker">{{ nameOf(teachers, form.teacher_id) || '选择老师' }} ▾</view>
			</picker>

			<template v-if="needTeacherGroup">
				<view class="group-label">选择至少 2 位老师（点选切换）</view>
				<view class="chips">
					<text
						v-for="t in teachers" :key="t.id"
						class="chip" :class="{ on: selectedTeachers.includes(t.id) }"
						@click="toggleTeacher(t.id)"
					>{{ t.name }}</text>
				</view>
			</template>

			<picker v-if="needClass" :range="classes" range-key="name" @change="(e) => (form.class_id = classes[e.detail.value].id)">
				<view class="picker">{{ nameOf(classes, form.class_id) || (form.type === 'course_unavailable' ? '全部班级（可选）' : '选择班级') }} ▾</view>
			</picker>
			<picker v-if="needCourse" :range="courses" range-key="label" @change="(e) => (form.course_id = courses[e.detail.value].id)">
				<view class="picker">{{ labelOf(courses, form.course_id) || '选择课程' }} ▾</view>
			</picker>

			<template v-if="needTime || needTimeOptional">
				<view v-if="needTimeOptional" class="group-label">时段范围（可选，不填=全课表）</view>
				<picker :range="dayOptions" @change="(e) => (form.day = dayValues[e.detail.value])">
					<view class="picker">{{ form.day ? '周' + '一二三四五六日'[form.day - 1] : (form.type === 'plan_fixed' ? '选择星期' : '每天') }} ▾</view>
				</picker>
				<view class="time-row">
					<input v-model.number="form.period_start" type="number" class="input time" placeholder="起始节" />
					<text>至</text>
					<input v-model.number="form.period_end" type="number" class="input time" placeholder="结束节" />
				</view>
			</template>
			<input v-if="form.type === 'teacher_max_per_day'" v-model.number="form.value"
				type="number" class="input" placeholder="每天最多几节课" />

			<button class="btn primary" :disabled="!canAdd" @click="add">添加并锁定</button>
			<view class="tip">也可以在「对话排课」里用自然语言添加约束</view>
		</view>

		<view v-for="c in list" :key="c.id" class="row">
			<view class="row-main">
				<text class="name">{{ describeConstraint(c) }}</text>
				<text class="sub">{{ c.locked ? '已锁定' : '未锁定' }}{{ c.hard ? '' : ' · 软约束' }}{{ c.source === 'chat' ? ' · 来自对话' : '' }}</text>
			</view>
			<view class="row-actions">
				<text class="toggle" @click="toggle(c)">{{ c.locked ? '解锁' : '锁定' }}</text>
				<text class="del" @click="remove(c)">删除</text>
			</view>
		</view>
		<view v-if="!list.length" class="empty">暂无约束。只有「已锁定」的约束参与排课。</view>
	</view>
</template>

<script setup>
import { ref, computed } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api, describeConstraint, writeViaTool } from '@/api/client.js'

const list = ref([])
const teachers = ref([])
const classes = ref([])
const courses = ref([])
const typeOptions = ref([
	{ label: '老师不可用时段', value: 'teacher_unavailable' },
	{ label: '班级不可用时段', value: 'class_unavailable' },
	{ label: '课程禁用时段', value: 'course_unavailable' },
	{ label: '固定课程到指定节次', value: 'plan_fixed' },
	{ label: '老师每天最多 N 节', value: 'teacher_max_per_day' },
	{ label: '老师同堂', value: 'teachers_same_slot' },
	{ label: '老师互斥', value: 'teachers_mutex' },
])
const ti = ref(0)
const dayValues = [null, 1, 2, 3, 4, 5, 6, 7]
const dayOptions = ['每天', '周一', '周二', '周三', '周四', '周五', '周六', '周日']
const selectedTeachers = ref([])
const form = ref(blankForm('teacher_unavailable'))

function blankForm(type) {
	return {
		type,
		teacher_id: null,
		class_id: null,
		course_id: null,
		day: null,
		period_start: null,
		period_end: null,
		value: null,
	}
}

const needTeacher = computed(() => ['teacher_unavailable', 'teacher_max_per_day'].includes(form.value.type))
const needTeacherGroup = computed(() => ['teachers_same_slot', 'teachers_mutex'].includes(form.value.type))
const needClass = computed(() => ['class_unavailable', 'plan_fixed', 'course_unavailable'].includes(form.value.type))
const needCourse = computed(() => ['plan_fixed', 'course_unavailable'].includes(form.value.type))
const needTime = computed(() => !['teacher_max_per_day', 'teachers_same_slot', 'teachers_mutex'].includes(form.value.type))
const needTimeOptional = computed(() => ['teachers_same_slot', 'teachers_mutex'].includes(form.value.type))
const classRequired = computed(() => form.value.type !== 'course_unavailable')

const canAdd = computed(() => {
	const f = form.value
	if (needTeacherGroup.value) return selectedTeachers.value.length >= 2
	if (needTeacher.value && !f.teacher_id) return false
	if (needClass.value && classRequired.value && !f.class_id) return false
	if (needCourse.value && !f.course_id) return false
	if (f.type === 'teacher_max_per_day') return f.value > 0
	if (f.type === 'plan_fixed' && !f.day) return false
	return f.period_start > 0
})

onShow(load)

function onType(e) {
	const idx = Number(e.detail.value)
	ti.value = idx
	form.value = blankForm(typeOptions.value[idx].value)
	selectedTeachers.value = []
}

function toggleTeacher(id) {
	const i = selectedTeachers.value.indexOf(id)
	if (i >= 0) selectedTeachers.value = selectedTeachers.value.filter((x) => x !== id)
	else selectedTeachers.value = [...selectedTeachers.value, id]
}

function nameOf(arr, id) {
	const x = arr.find((i) => i.id === id)
	return x ? x.name : ''
}

function labelOf(arr, id) {
	const x = arr.find((i) => i.id === id)
	return x ? (x.label || x.name) : ''
}

async function load() {
	try {
		const s = await api.summary()
		teachers.value = s.teachers
		classes.value = s.classes
		courses.value = s.courses
		list.value = await api.listConstraints()
		try {
			const catalog = await api.constraintCatalog()
			if (Array.isArray(catalog) && catalog.length) {
				typeOptions.value = catalog.map((t) => ({ label: t.label, value: t.type }))
			}
		} catch (_) { /* catalog 可选 */ }
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function add() {
	try {
		const body = { ...form.value, locked: true, source: 'manual' }
		if (needTeacherGroup.value) {
			body.payload = { teacher_ids: [...selectedTeachers.value] }
			body.teacher_id = null
		}
		await writeViaTool('upsert_constraint', body)
		form.value = blankForm(form.value.type)
		selectedTeachers.value = []
		load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function toggle(c) {
	try {
		await api.updateConstraint(c.id, { locked: !c.locked })
		load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

function remove(c) {
	uni.showModal({
		title: '确认删除',
		content: `删除约束「${describeConstraint(c)}」？`,
		success: async (r) => {
			if (!r.confirm) return
			try {
				await writeViaTool('delete_constraint', { id: c.id })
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
.input { background: #f2f3f5; border-radius: 8rpx; padding: 16rpx 20rpx; font-size: 27rpx; margin-bottom: 14rpx; }
.time-row { display: flex; align-items: center; gap: 12rpx; }
.time { width: 180rpx; }
.group-label { font-size: 24rpx; color: #86909c; margin-bottom: 10rpx; }
.chips { display: flex; flex-wrap: wrap; gap: 12rpx; margin-bottom: 14rpx; }
.chip {
	padding: 10rpx 18rpx; border-radius: 8rpx; background: #f2f3f5;
	font-size: 26rpx; color: #4e5969;
}
.chip.on { background: #e8f3ff; color: #2f6fed; }
.tip { font-size: 23rpx; color: #86909c; margin-top: 12rpx; }
.row {
	background: #fff; border-radius: 12rpx; padding: 24rpx; margin-bottom: 12rpx;
	display: flex; justify-content: space-between; align-items: center;
}
.row-main { flex: 1; }
.name { font-size: 28rpx; display: block; }
.sub { font-size: 23rpx; color: #86909c; }
.row-actions { display: flex; gap: 20rpx; }
.toggle { color: #2f6fed; font-size: 26rpx; }
.del { color: #cf1322; font-size: 26rpx; }
.empty { text-align: center; color: #86909c; margin-top: 60rpx; font-size: 26rpx; }
.primary { background: #2f6fed; color: #fff; font-size: 27rpx; }
</style>
