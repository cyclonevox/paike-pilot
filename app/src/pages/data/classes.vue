<template>
	<view class="page">
		<view class="form">
			<input v-model="form.name" class="input" placeholder="班名（如 三年级1班）" />
			<input v-model="form.grade" class="input" placeholder="年级（如 三年级）" />
			<button class="btn primary" :disabled="!form.name.trim()" @click="add">添加</button>
		</view>
		<view v-for="c in list" :key="c.id" class="row">
			<view>
				<text class="name">{{ c.name }}</text>
				<text class="sub">{{ c.grade || '' }}</text>
			</view>
			<text class="del" @click="remove(c)">删除</text>
		</view>
		<view v-if="!list.length" class="empty">还没有班级，先在上方添加</view>
	</view>
</template>

<script setup>
import { ref } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api } from '@/api/client.js'

const list = ref([])
const form = ref({ name: '', grade: '' })

onShow(load)

async function load() {
	try {
		list.value = await api.listClasses()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function add() {
	try {
		await api.createClass({ name: form.value.name.trim(), grade: form.value.grade.trim() || null })
		form.value = { name: '', grade: '' }
		load()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

function remove(c) {
	uni.showModal({
		title: '确认删除',
		content: `删除「${c.name}」将同时删除其授课计划、约束和课表`,
		success: async (r) => {
			if (!r.confirm) return
			try {
				await api.deleteClass(c.id)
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
.name { font-size: 29rpx; font-weight: 600; margin-right: 16rpx; }
.sub { font-size: 24rpx; color: #86909c; }
.del { color: #cf1322; font-size: 26rpx; }
.empty { text-align: center; color: #86909c; margin-top: 60rpx; font-size: 26rpx; }
.primary { background: #2f6fed; color: #fff; font-size: 27rpx; }
</style>
