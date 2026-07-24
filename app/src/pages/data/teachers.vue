<template>
	<view class="page">
		<DynamicEntityForm
			v-if="schema"
			:schema="schema"
			v-model="form"
			submit-label="添加"
			@submit="add"
		/>
		<view v-for="t in list" :key="t.id" class="row">
			<view class="info">
				<text class="name">{{ t.name }}</text>
				<text class="sub">{{ teachingText(t) }}</text>
			</view>
			<text class="del" @click="remove(t)">删除</text>
		</view>
		<view v-if="!list.length" class="empty">还没有老师，先在上方添加。同一老师可通过「授课计划」教多门不同年级课程。</view>
	</view>
</template>

<script setup>
import { ref } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api, writeViaTool } from '@/api/client.js'
import DynamicEntityForm from '@/components/DynamicEntityForm.vue'

const list = ref([])
const form = ref({ name: '', subject: '' })
const schema = ref(null)

onShow(load)

function teachingText(t) {
	const items = t.teaching || []
	if (items.length) return items.map((x) => x.label).join('、')
	if (t.subject) return `备注：${t.subject}`
	return '尚未安排授课'
}

async function load() {
	try {
		list.value = await api.listTeachers()
		if (!schema.value) {
			const catalog = await api.entityCatalog()
			const raw = (catalog || []).find((e) => e.name === 'teacher')
			schema.value = {
				name: 'teacher',
				label: '老师',
				fields: ['name', 'subject'],
				required: ['name'],
				...(raw || {}),
				fields: ['name', 'subject'],
				required: ['name'],
			}
		}
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function add(payload) {
	try {
		await writeViaTool('upsert_teacher', {
			name: (payload.name || '').trim(),
			subject: (payload.subject || '').trim() || null,
		})
		form.value = { name: '', subject: '' }
		load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

function remove(t) {
	uni.showModal({
		title: '确认删除',
		content: `删除「${t.name}」将同时删除其授课计划、约束和相关课表`,
		success: async (r) => {
			if (!r.confirm) return
			try {
				await writeViaTool('delete_teacher', { id: t.id })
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
.info { flex: 1; min-width: 0; padding-right: 16rpx; }
.name { font-size: 29rpx; font-weight: 600; display: block; }
.sub { font-size: 24rpx; color: #86909c; display: block; margin-top: 6rpx; line-height: 1.5; }
.del { color: #cf1322; font-size: 26rpx; flex-shrink: 0; }
.empty { text-align: center; color: #86909c; margin-top: 60rpx; font-size: 26rpx; padding: 0 40rpx; line-height: 1.6; }
</style>
