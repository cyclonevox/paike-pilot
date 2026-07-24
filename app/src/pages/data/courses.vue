<template>
	<view class="page">
		<view class="form">
			<input v-model="form.name" class="input" placeholder="课程名（如 数学）" />
			<input v-model="form.grade" class="input" placeholder="年级（如 三年级）" />
			<button class="btn primary" :disabled="!canAdd" @click="add">添加</button>
		</view>
		<view v-for="c in list" :key="c.id" class="row">
			<text class="name">{{ c.label || (c.grade + '·' + c.name) }}</text>
			<text class="del" @click="remove(c)">删除</text>
		</view>
		<view v-if="!list.length" class="empty">还没有课程。课程按年级分条，例如「三年级·数学」「八年级·数学」是两门课。</view>
	</view>
</template>

<script setup>
import { ref, computed } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api } from '@/api/client.js'

const list = ref([])
const form = ref({ name: '', grade: '' })
const canAdd = computed(() => form.value.name.trim() && form.value.grade.trim())

onShow(load)

async function load() {
	try {
		list.value = await api.listCourses()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function add() {
	try {
		await api.createCourse({
			name: form.value.name.trim(),
			grade: form.value.grade.trim(),
		})
		form.value = { name: '', grade: '' }
		load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

function remove(c) {
	const label = c.label || `${c.grade}·${c.name}`
	uni.showModal({
		title: '确认删除',
		content: `删除「${label}」将同时删除相关授课计划、约束和课表`,
		success: async (r) => {
			if (!r.confirm) return
			try {
				await api.deleteCourse(c.id)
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
.input { background: #f2f3f5; border-radius: 8rpx; padding: 16rpx 20rpx; font-size: 27rpx; margin-bottom: 14rpx; }
.row {
	background: #fff; border-radius: 12rpx; padding: 24rpx; margin-bottom: 12rpx;
	display: flex; justify-content: space-between; align-items: center;
}
.name { font-size: 29rpx; font-weight: 600; }
.del { color: #cf1322; font-size: 26rpx; }
.empty { text-align: center; color: #86909c; margin-top: 60rpx; font-size: 26rpx; padding: 0 40rpx; line-height: 1.6; }
.primary { background: #2f6fed; color: #fff; font-size: 27rpx; }
</style>
