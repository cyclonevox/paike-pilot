<template>
	<view class="dyn-form">
		<template v-for="f in fields" :key="f">
			<input
				v-if="isNumber(f)"
				:value="model[f] ?? ''"
				type="number"
				class="input"
				:placeholder="placeholder(f)"
				@input="(e) => setField(f, numVal(e))"
			/>
			<input
				v-else
				:value="model[f] ?? ''"
				class="input"
				:placeholder="placeholder(f)"
				@input="(e) => setField(f, strVal(e))"
			/>
		</template>
		<button class="btn primary" :disabled="!canSubmit" @click="onSubmit">
			{{ submitLabel }}
		</button>
	</view>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
	schema: { type: Object, required: true },
	modelValue: { type: Object, default: () => ({}) },
	submitLabel: { type: String, default: '添加' },
})
const emit = defineEmits(['submit', 'update:modelValue'])

const model = computed(() => props.modelValue || {})
const fields = computed(() => (props.schema && props.schema.fields) || [])
const required = computed(() => new Set((props.schema && props.schema.required) || []))

const PLACEHOLDERS = {
	name: '名称',
	subject: '备注（可选）',
	grade: '年级',
	note: '备注（可选）',
	weekly_count: '每周节数',
}

function placeholder(f) {
	const base = PLACEHOLDERS[f] || f
	if (required.value.has(f)) return base.replace('（可选）', '')
	return base.includes('可选') ? base : `${base}（可选）`
}

function isNumber(f) {
	return ['weekly_count', 'class_id', 'course_id', 'teacher_id', 'max_periods_per_day'].includes(f)
}

function strVal(e) {
	return e.detail ? e.detail.value : (e.target && e.target.value) || ''
}

function numVal(e) {
	const raw = strVal(e)
	if (raw === '' || raw == null) return null
	const n = Number(raw)
	return Number.isFinite(n) ? n : null
}

function setField(f, v) {
	emit('update:modelValue', { ...model.value, [f]: v })
}

const canSubmit = computed(() => {
	for (const f of required.value) {
		const v = model.value[f]
		if (v == null || String(v).trim() === '') return false
	}
	return true
})

function onSubmit() {
	if (!canSubmit.value) return
	emit('submit', { ...model.value })
}
</script>

<style scoped>
.dyn-form { background: #fff; border-radius: 12rpx; padding: 20rpx; margin-bottom: 20rpx; }
.input { background: #f2f3f5; border-radius: 8rpx; padding: 16rpx 20rpx; font-size: 27rpx; margin-bottom: 14rpx; }
.primary { background: #2f6fed; color: #fff; font-size: 27rpx; }
</style>
