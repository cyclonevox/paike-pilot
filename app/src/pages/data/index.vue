<template>
	<view class="page">
		<view class="cell" v-for="m in menus" :key="m.url" @click="go(m.url)">
			<view>
				<view class="cell-title">{{ m.title }}</view>
				<view class="cell-desc">{{ m.desc }}</view>
			</view>
			<text class="arrow">›</text>
		</view>
	</view>
</template>

<script setup>
const menus = [
	{ url: '/pages/data/teachers', title: '老师', desc: '姓名；一师多科靠授课计划' },
	{ url: '/pages/data/classes', title: '班级', desc: '年级、班名' },
	{ url: '/pages/data/courses', title: '课程', desc: '按年级分条，如三年级·数学' },
	{ url: '/pages/data/plans', title: '授课计划', desc: '某班某课程每周几节、谁来教' },
	{ url: '/pages/data/constraints', title: '排课约束', desc: '手工添加/管理锁定规则' },
]
function go(url) {
	uni.navigateTo({ url })
}
</script>

<style scoped>
.page { padding: 20rpx; }
.cell {
	background: #fff; border-radius: 12rpx; padding: 28rpx 24rpx; margin-bottom: 14rpx;
	display: flex; justify-content: space-between; align-items: center;
}
.cell-title { font-size: 30rpx; font-weight: 600; }
.cell-desc { font-size: 24rpx; color: #86909c; margin-top: 4rpx; }
.arrow { color: #c9cdd4; font-size: 36rpx; }
</style>
