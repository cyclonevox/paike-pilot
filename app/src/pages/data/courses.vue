<template>
	<view class="page">
		<DynamicEntityForm
			v-if="schema"
			:schema="schema"
			v-model="form"
			submit-label="添加"
			@submit="add"
		/>
		<view v-for="c in list" :key="c.id" class="row">
			<text class="name">{{ c.label || (c.grade + '·' + c.name) }}</text>
			<text class="del" @click="remove(c)">删除</text>
		</view>
		<view v-if="!list.length" class="empty">还没有课程。课程按年级分条，例如「三年级·数学」「八年级·数学」是两门课。</view>
	</view>
</template>

<script setup>
import { ref } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api, writeViaTool } from '@/api/client.js'
import DynamicEntityForm from '@/components/DynamicEntityForm.vue'

const list = ref([])
const form = ref({ name: '', grade: '' })
const schema = ref(null)

onShow(load)

async function load() {
	try {
		list.value = await api.listCourses()
		if (!schema.value) {
			const catalog = await api.entityCatalog()
			const raw = (catalog || []).find((e) => e.name === 'course')
			schema.value = {
				name: 'course',
				label: '课程',
				fields: ['name', 'grade'],
				required: ['name', 'grade'],
				...(raw || {}),
				fields: ['name', 'grade'],
				required: ['name', 'grade'],
			}
		}
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function add(payload) {
	try {
		await writeViaTool('upsert_course', {
			name: (payload.name || '').trim(),
			grade: (payload.grade || '').trim(),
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
				await writeViaTool('delete_course', { id: c.id })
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
.row {
	background: #fff; border-radius: 12rpx; padding: 24rpx; margin-bottom: 12rpx;
	display: flex; justify-content: space-between; align-items: center;
}
.name { font-size: 29rpx; font-weight: 600; }
.del { color: #cf1322; font-size: 26rpx; }
.empty { text-align: center; color: #86909c; margin-top: 60rpx; font-size: 26rpx; padding: 0 40rpx; line-height: 1.6; }
</style>
