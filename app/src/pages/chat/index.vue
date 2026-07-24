<template>
	<view class="page" :style="pageStyle">
		<scroll-view class="messages" scroll-y :scroll-into-view="lastId" :scroll-with-animation="true">
			<view v-for="(m, i) in messages" :key="i" :id="'m' + i">
				<!-- 用户消息 -->
				<view v-if="m.role === 'user'" class="msg user">{{ m.text }}</view>
				<!-- 系统文本 -->
				<view v-else-if="m.role === 'sys'" class="msg sys">{{ m.text }}</view>
				<!-- 约束草案确认卡 -->
				<view v-else-if="m.role === 'draft'" class="draft">
					<view class="draft-title">我理解为你想要：</view>
					<view class="draft-summary">{{ m.draft.summary }}</view>
					<view v-for="(c, j) in m.draft.constraints" :key="j" class="draft-item">
						· {{ describe(c) }}
					</view>
					<view v-if="m.draft.questions.length" class="draft-questions">
						<view v-for="(q, j) in m.draft.questions" :key="j">❓ {{ q }}</view>
					</view>
					<view v-if="!m.done" class="draft-actions">
						<button v-if="m.draft.constraints.length" class="btn primary small"
							:disabled="m.confirming" @click="confirm(m)">
							{{ m.confirming ? '锁定中…' : '确认锁定' }}
						</button>
						<button class="btn small" @click="discard(m)">放弃</button>
					</view>
					<view v-else class="draft-done">✓ 已锁定，点「重新排课」后生效</view>
				</view>
			</view>
			<view :id="lastId"></view>
		</scroll-view>

		<!-- 已锁定约束 -->
		<view v-if="locked.length" class="locked">
			<view class="locked-title" @click="showLocked = !showLocked">
				已锁定约束（{{ locked.length }}）{{ showLocked ? '▲' : '▼' }}
			</view>
			<view v-show="showLocked">
				<view v-for="c in locked" :key="c.id" class="locked-item">
					<text class="locked-text">{{ describeConstraint(c) }}{{ c.hard ? '' : '（软）' }}</text>
					<text class="locked-del" @click="removeConstraint(c)">删除</text>
				</view>
				<button class="btn primary run" :disabled="running" @click="run">
					{{ running ? '排课中…' : '重新排课' }}
				</button>
			</view>
		</view>

		<view class="inputbar" @click="focusInput">
			<input
				:id="inputId"
				v-model="input"
				class="input"
				placeholder="例如：张老师周五下午不排课"
				confirm-type="send"
				:adjust-position="true"
				:hold-keyboard="true"
				@confirm="send"
				@focus="onInputFocus"
			/>
			<button class="btn primary send" :disabled="sending || !input.trim()" @click.stop="send">
				{{ sending ? '…' : '发送' }}
			</button>
		</view>
	</view>
</template>

<script setup>
import { ref, computed, nextTick, onMounted, onUnmounted } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api, describeConstraint } from '@/api/client.js'

const messages = ref([
	{ role: 'sys', text: '用一句话告诉我你的排课要求，我会解析成规则，你确认后锁定生效。例如：\n· 张建国周五下午不排课\n· 三年级2班的体育固定在周二第5节\n· 李秀兰每天最多4节课' },
])
const input = ref('')
const sending = ref(false)
const running = ref(false)
const locked = ref([])
const showLocked = ref(false)
const lastId = ref('m-end')
const inputId = 'chat-input'
const vvBottom = ref(0)

const pageStyle = computed(() => ({
	'--vv-bottom': `${vvBottom.value}px`,
}))

// 草案卡片里的约束带 display_names（无 *_name 字段），先转成统一展示结构
function describe(c) {
	return describeConstraint({
		...c,
		teacher_name: c.teacher_name || names.value.teachers[c.teacher_id],
		class_name: c.class_name || names.value.classes[c.class_id],
		course_name: c.course_name || names.value.courses[c.course_id],
	})
}

const names = ref({ teachers: {}, classes: {}, courses: {} })

onShow(loadLocked)

function syncViewport() {
	// #ifdef H5
	try {
		const vv = window.visualViewport
		if (!vv) {
			vvBottom.value = 0
			return
		}
		// 布局视口底部被浏览器工具栏 / 软键盘遮住的高度
		vvBottom.value = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop))
	} catch (_) {
		vvBottom.value = 0
	}
	// #endif
}

function onInputFocus() {
	syncViewport()
	// 聚焦后再滚一次，避免键盘顶起后输入条仍被挡
	setTimeout(syncViewport, 50)
	setTimeout(syncViewport, 300)
}

function focusInput() {
	// #ifdef H5
	try {
		const el = document.getElementById(inputId)
		const native = el && (el.querySelector('input') || el)
		if (native && typeof native.focus === 'function') native.focus()
	} catch (_) {}
	// #endif
	// #ifndef H5
	// 小程序端由系统处理；点输入条空白处时尝试聚焦
	// #endif
}

function scrollToEnd() {
	lastId.value = ''
	nextTick(() => {
		lastId.value = 'm-end'
	})
}

onMounted(() => {
	// #ifdef H5
	const vv = window.visualViewport
	if (vv) {
		vv.addEventListener('resize', syncViewport)
		vv.addEventListener('scroll', syncViewport)
	}
	window.addEventListener('resize', syncViewport)
	syncViewport()
	// #endif
})

onUnmounted(() => {
	// #ifdef H5
	const vv = window.visualViewport
	if (vv) {
		vv.removeEventListener('resize', syncViewport)
		vv.removeEventListener('scroll', syncViewport)
	}
	window.removeEventListener('resize', syncViewport)
	// #endif
})

async function loadLocked() {
	try {
		const [s, cons] = await Promise.all([api.summary(), api.listConstraints()])
		names.value = {
			teachers: Object.fromEntries(s.teachers.map((t) => [t.id, t.name])),
			classes: Object.fromEntries(s.classes.map((c) => [c.id, c.name])),
			courses: Object.fromEntries(s.courses.map((c) => [c.id, c.name])),
		}
		locked.value = cons.filter((c) => c.locked)
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	}
}

async function send() {
	const text = input.value.trim()
	if (!text || sending.value) return
	messages.value.push({ role: 'user', text })
	input.value = ''
	sending.value = true
	scrollToEnd()
	try {
		const draft = await api.chatParse(text)
		if (draft.understood || draft.constraints.length) {
			messages.value.push({ role: 'draft', draft: { ...draft, questions: draft.questions || [] }, done: false, confirming: false })
		} else {
			const qs = (draft.questions || []).join('\n')
			messages.value.push({ role: 'sys', text: `我没完全理解：\n${qs || '请换个说法试试'}` })
		}
	} catch (e) {
		messages.value.push({ role: 'sys', text: `出错了：${e.message}` })
	} finally {
		sending.value = false
		scrollToEnd()
		nextTick(focusInput)
	}
}

async function confirm(m) {
	m.confirming = true
	try {
		await api.bulkConstraints(m.draft.constraints.map((c) => ({
			type: c.type, teacher_id: c.teacher_id, class_id: c.class_id,
			course_id: c.course_id, day: c.day, period_start: c.period_start,
			period_end: c.period_end, value: c.value, note: c.note, source: 'chat',
		})))
		m.done = true
		uni.showToast({ title: '已锁定', icon: 'none' })
		loadLocked()
	} catch (e) {
		uni.showToast({ title: e.message, icon: 'none' })
	} finally {
		m.confirming = false
	}
}

function discard(m) {
	const i = messages.value.indexOf(m)
	if (i >= 0) messages.value.splice(i, 1)
}

async function removeConstraint(c) {
	uni.showModal({
		title: '删除约束',
		content: '确定删除这条已锁定约束？',
		success: async (r) => {
			if (!r.confirm) return
			try {
				await api.deleteConstraint(c.id)
				loadLocked()
			} catch (e) {
				uni.showToast({ title: e.message, icon: 'none' })
			}
		},
	})
}

async function run() {
	running.value = true
	try {
		const r = await api.runSchedule()
		messages.value.push({
			role: 'sys',
			text: `排课完成：已排 ${r.placed} 节${r.unplaced_count ? `，${r.unplaced_count} 节未排上（见课表页提示）` : '，全部排满'}。`,
		})
		scrollToEnd()
	} catch (e) {
		messages.value.push({ role: 'sys', text: `排课失败：${e.message}` })
		scrollToEnd()
	} finally {
		running.value = false
	}
}
</script>

<style scoped>
.page {
	display: flex;
	flex-direction: column;
	box-sizing: border-box;
	/* 预留浏览器底栏 / 键盘遮挡高度（H5 visualViewport 写入 --vv-bottom） */
	padding-bottom: calc(var(--vv-bottom, 0px) + env(safe-area-inset-bottom, 0px));
}
/* #ifdef H5 */
.page {
	/* 100dvh 随浏览器工具栏显隐变化，比 100vh 更不容易被挡 */
	height: calc(100dvh - var(--window-top, 44px) - var(--window-bottom, 50px));
	max-height: calc(100dvh - var(--window-top, 44px) - var(--window-bottom, 50px));
}
@supports not (height: 100dvh) {
	.page {
		height: calc(100vh - var(--window-top, 44px) - var(--window-bottom, 50px));
		max-height: calc(100vh - var(--window-top, 44px) - var(--window-bottom, 50px));
	}
}
/* #endif */
/* #ifndef H5 */
.page { height: 100%; }
/* #endif */
.messages { flex: 1; min-height: 0; padding: 20rpx; }
.msg { max-width: 80%; padding: 16rpx 20rpx; border-radius: 14rpx; margin-bottom: 16rpx; font-size: 27rpx; white-space: pre-wrap; }
.user { background: #2f6fed; color: #fff; margin-left: auto; }
.sys { background: #fff; color: #1d2129; }
.draft { background: #fff; border: 2rpx solid #2f6fed; border-radius: 14rpx; padding: 20rpx; margin-bottom: 16rpx; }
.draft-title { font-size: 24rpx; color: #86909c; margin-bottom: 8rpx; }
.draft-summary { font-size: 28rpx; font-weight: 600; margin-bottom: 10rpx; }
.draft-item { font-size: 26rpx; color: #1d2129; padding: 4rpx 0; }
.draft-questions { margin-top: 10rpx; font-size: 25rpx; color: #ad6800; }
.draft-actions { display: flex; gap: 16rpx; margin-top: 16rpx; }
.draft-done { margin-top: 12rpx; color: #389e0d; font-size: 25rpx; }
.locked { flex-shrink: 0; background: #fff; border-top: 2rpx solid #e5e6eb; padding: 16rpx 20rpx; }
.locked-title { font-size: 26rpx; color: #555; }
.locked-item { display: flex; justify-content: space-between; padding: 10rpx 0; font-size: 26rpx; }
.locked-del { color: #cf1322; }
.run { margin: 12rpx 0 4rpx; }
.inputbar {
	flex-shrink: 0;
	display: flex;
	gap: 12rpx;
	align-items: center;
	padding: 16rpx 20rpx;
	background: #fff;
	border-top: 2rpx solid #e5e6eb;
	/* 贴在页面内容底部；配合 page padding-bottom 躲过浏览器底栏 */
	position: sticky;
	bottom: 0;
	z-index: 20;
}
.input { flex: 1; background: #f2f3f5; border-radius: 32rpx; padding: 14rpx 28rpx; font-size: 27rpx; }
.send { border-radius: 32rpx; flex-shrink: 0; }
.small { padding: 0 28rpx; height: 60rpx; line-height: 60rpx; font-size: 26rpx; }
.primary { background: #2f6fed; color: #fff; }
</style>
