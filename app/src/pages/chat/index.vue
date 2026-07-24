<template>
	<view class="page shell" :style="pageStyle">
		<view class="main-col">
			<view class="topbar">
				<text class="topbar-hint">对话为主壳：可改主数据与约束，确认后写入；下方可看当前课表摘要</text>
				<button class="btn small ghost" :disabled="sending || messages.length <= 1" @click="clearChat">
					清空对话
				</button>
			</view>

			<scroll-view class="messages" scroll-y :scroll-into-view="lastId" :scroll-with-animation="true">
				<view v-for="(m, i) in messages" :key="i" :id="'m' + i">
					<view v-if="m.role === 'user'" class="msg user">{{ m.text }}</view>
					<view v-else-if="m.role === 'pending'" class="msg pending">
						<text class="pending-dot">●</text>
						{{ m.text || '处理中…' }}
					</view>
					<view v-else-if="m.role === 'sys'" class="msg sys">{{ m.text }}</view>
					<view v-else-if="m.role === 'draft'" class="draft">
						<view class="draft-title">我理解为你想要：</view>
						<view class="draft-summary">{{ m.draft.summary }}</view>
						<view v-for="(d, j) in (m.draft.tool_drafts || [])" :key="'t' + j" class="draft-item">
							· {{ describeTool(d) }}
						</view>
						<view v-if="!(m.draft.tool_drafts || []).length" v-for="(c, j) in (m.draft.constraints || [])" :key="'c' + j" class="draft-item">
							· {{ describe(c) }}
						</view>
						<view v-if="m.draft.questions && m.draft.questions.length" class="draft-questions">
							<view v-for="(q, j) in m.draft.questions" :key="j">❓ {{ q }}</view>
						</view>
						<view v-if="!m.done" class="draft-actions">
							<button v-if="(m.draft.tool_drafts || []).length || (m.draft.constraints || []).length"
								class="btn primary small" :disabled="m.confirming" @click="confirm(m, false)">
								{{ m.confirming ? '提交中…' : '确认执行' }}
							</button>
							<button v-if="(m.draft.tool_drafts || []).length || (m.draft.constraints || []).length"
								class="btn small" :disabled="m.confirming" @click="confirm(m, true)">
								确认并排课
							</button>
							<button class="btn small" @click="discard(m)">放弃</button>
						</view>
						<view v-else class="draft-done">✓ 已确认落库{{ m.scheduled ? '并已排课' : '。可点「重新排课」或「确认并排课」' }}</view>
					</view>
				</view>
				<view id="m-end"></view>
			</scroll-view>

			<view v-if="locked.length" class="locked">
				<view class="locked-title" @click="showLocked = !showLocked">
					已锁定约束（{{ locked.length }}）{{ showLocked ? '▲' : '▼' }}
				</view>
				<view v-show="showLocked">
					<view v-for="c in locked" :key="c.id" class="locked-item">
						<text class="locked-text">{{ describeConstraint(c) }}</text>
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
					placeholder="例如：加一个班 / 张老师周五下午不排课"
					confirm-type="send"
					:disabled="sending"
					:adjust-position="true"
					:hold-keyboard="true"
					@confirm="send"
					@focus="onInputFocus"
				/>
				<button class="btn primary send" :disabled="sending || !input.trim()" @click.stop="send">
					{{ sending ? '处理中' : '发送' }}
				</button>
			</view>
		</view>

		<!-- 课表摘要面板：窄屏在下，宽屏 H5 在旁 -->
		<view class="side-panel schedule-panel">
			<view class="panel-head" @click="showPanel = !showPanel">
				<text class="panel-title">当前课表</text>
				<text class="panel-meta">{{ scheduleMeta }}</text>
				<text class="panel-toggle">{{ showPanel ? '收起' : '展开' }}</text>
			</view>
			<view v-show="showPanel" class="panel-body">
				<view v-if="unplacedCount" class="panel-warn">未排 {{ unplacedCount }} 节（详见课表页）</view>
				<view v-if="!panelEntries.length" class="panel-empty">暂无课表，确认约束后可「确认并排课」</view>
				<TimetableGrid
					v-else
					:entries="panelEntries"
					:settings="settings"
					:show-teacher="false"
				/>
				<button class="btn small panel-link" @click="goSchedule">打开完整课表</button>
			</view>
		</view>
	</view>
</template>

<script setup>
import { ref, computed, nextTick, onMounted, onUnmounted } from 'vue'
import { onShow } from '@dcloudio/uni-app'
import { api, describeConstraint, describeToolDraft, writeViaTool } from '@/api/client.js'
import TimetableGrid from '@/components/TimetableGrid.vue'

const WELCOME = {
	role: 'sys',
	text: '这里是排课工作台：用自然语言改主数据或约束，确认后写入；可一键排课。例如：\n· 帮我加一个三年级4班\n· 张建国周五下午不排课\n· 体育不要排在上午\n· 陈静和刘洋互斥',
}

const messages = ref([{ ...WELCOME }])
const input = ref('')
const sending = ref(false)
const running = ref(false)
const locked = ref([])
const showLocked = ref(false)
const lastId = ref('m-end')
const inputId = 'chat-input'
const vvBottom = ref(0)
const showPanel = ref(true)
const panelEntries = ref([])
const settings = ref({ days_per_week: 5, periods_per_day: 8 })
const unplacedCount = ref(0)
const currentRunId = ref('')
const panelClassName = ref('')

const pageStyle = computed(() => ({
	'--vv-bottom': `${vvBottom.value}px`,
}))

const scheduleMeta = computed(() => {
	const parts = []
	if (panelClassName.value) parts.push(panelClassName.value)
	if (currentRunId.value) parts.push(`已排 ${panelEntries.value.length}`)
	else parts.push('无版本')
	return parts.join(' · ')
})

function describeTool(d) {
	return describeToolDraft(d)
}

function describe(c) {
	return describeConstraint({
		...c,
		teacher_name: c.teacher_name || names.value.teachers[c.teacher_id],
		class_name: c.class_name || names.value.classes[c.class_id],
		course_name: c.course_name || names.value.courses[c.course_id],
		teacher_names: c.teacher_names || (c.display_names && c.display_names.teachers) || (
			(c.payload && c.payload.teacher_ids || []).map((id) => names.value.teachers[id] || id)
		),
	})
}

const names = ref({ teachers: {}, classes: {}, courses: {} })

onShow(() => {
	loadLocked()
	loadSchedulePanel()
})

function goSchedule() {
	uni.switchTab({ url: '/pages/schedule/index' })
}

async function loadSchedulePanel() {
	try {
		const s = await api.summary()
		settings.value = s.settings || settings.value
		const classes = s.classes || []
		if (!classes.length) {
			panelEntries.value = []
			panelClassName.value = ''
			currentRunId.value = ''
			unplacedCount.value = 0
			return
		}
		const cl = classes[0]
		panelClassName.value = cl.name
		const data = await api.getSchedule(`class_id=${cl.id}`)
		panelEntries.value = data.entries || []
		unplacedCount.value = (data.unplaced || []).reduce((n, u) => n + (u.missing || 0), 0)
		const runs = await api.listScheduleRuns()
		const cur = (runs || []).find((x) => x.is_current)
		currentRunId.value = cur ? cur.run_id : ''
	} catch (_) {
		/* 面板失败不挡对话 */
	}
}

function syncViewport() {
	// #ifdef H5
	try {
		const vv = window.visualViewport
		if (!vv) {
			vvBottom.value = 0
			return
		}
		vvBottom.value = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop))
	} catch (_) {
		vvBottom.value = 0
	}
	// #endif
}

function onInputFocus() {
	syncViewport()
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
}

function scrollToEnd() {
	lastId.value = ''
	nextTick(() => {
		lastId.value = 'm-end'
	})
}

/** 发给后端的多轮上下文（不含欢迎语 / 处理中 / 本轮将发的那句） */
function buildHistory() {
	const hist = []
	for (const m of messages.value) {
		if (m.role === 'user' && m.text) {
			hist.push({ role: 'user', content: m.text })
		} else if (m.role === 'draft' && m.draft) {
			const lines = [m.draft.summary || '']
			for (const c of m.draft.constraints || []) {
				lines.push('· ' + describe(c))
			}
			for (const q of m.draft.questions || []) {
				lines.push('❓ ' + q)
			}
			if (m.done) lines.push('（用户已确认锁定）')
			hist.push({ role: 'assistant', content: lines.filter(Boolean).join('\n') })
		} else if (m.role === 'sys' && m.fromModel && m.text) {
			hist.push({ role: 'assistant', content: m.text })
		}
	}
	// 当前用户句已 push 进 messages，发给 API 时放在 message 字段，历史里去掉最后一条 user
	if (hist.length && hist[hist.length - 1].role === 'user') {
		hist.pop()
	}
	return hist.slice(-12)
}

function clearChat() {
	if (sending.value) return
	uni.showModal({
		title: '清空对话',
		content: '清空后模型不再记得本页追问；已锁定的约束不会删除。',
		success: (r) => {
			if (!r.confirm) return
			messages.value = [{ ...WELCOME }]
			scrollToEnd()
		},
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
	messages.value.push({ role: 'pending', text: '处理中…' })
	scrollToEnd()
	const history = buildHistory()
	try {
		const draft = await api.chatParse(text, history)
		// 去掉 pending
		messages.value = messages.value.filter((m) => m.role !== 'pending')
		if (draft.understood || (draft.tool_drafts && draft.tool_drafts.length) ||
			(draft.constraints && draft.constraints.length)) {
			messages.value.push({
				role: 'draft',
				draft: {
					...draft,
					questions: draft.questions || [],
					tool_drafts: draft.tool_drafts || [],
					constraints: draft.constraints || [],
				},
				done: false,
				confirming: false,
			})
		} else {
			const qs = (draft.questions || []).join('\n')
			messages.value.push({
				role: 'sys',
				fromModel: true,
				text: `我没完全理解：\n${qs || '请换个说法试试'}`,
			})
		}
	} catch (e) {
		messages.value = messages.value.filter((m) => m.role !== 'pending')
		messages.value.push({ role: 'sys', fromModel: true, text: `出错了：${e.message}` })
	} finally {
		sending.value = false
		scrollToEnd()
		nextTick(focusInput)
	}
}

async function confirm(m, alsoSchedule) {
	m.confirming = true
	try {
		let drafts = m.draft.tool_drafts || []
		if (!drafts.length && m.draft.constraints && m.draft.constraints.length) {
			await api.bulkConstraints(m.draft.constraints.map((c) => ({
				type: c.type, teacher_id: c.teacher_id, class_id: c.class_id,
				course_id: c.course_id, day: c.day, period_start: c.period_start,
				period_end: c.period_end, value: c.value,
				payload: c.payload || {}, note: c.note, source: 'chat',
			})))
		} else {
			const r = await api.toolsCommit({ drafts })
			if (!r.ok) {
				const err = (r.results || []).find((x) => !x.ok)
				throw new Error((err && err.error) || '提交失败')
			}
		}
		m.done = true
		m.scheduled = false
		uni.showToast({ title: '已确认', icon: 'none' })
		await loadLocked()
		if (alsoSchedule) {
			await run()
			m.scheduled = true
		}
		await loadSchedulePanel()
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
				await writeViaTool('delete_constraint', { id: c.id })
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
		const status = r.status || 'feasible'
		if (status === 'partial') {
			messages.value.push({
				role: 'sys',
				fromModel: true,
				text: `排课部分完成：已排 ${r.placed} 节，${r.unplaced_count} 节未排上（硬约束均满足，见课表摘要）。`,
			})
		} else {
			messages.value.push({
				role: 'sys',
				fromModel: true,
				text: `排课完成：已排 ${r.placed} 节${r.unplaced_count ? `，${r.unplaced_count} 节未排上（见课表摘要/课表页）` : '，全部排满'}。`,
			})
		}
		scrollToEnd()
		await loadSchedulePanel()
	} catch (e) {
		const msg = e.message || String(e)
		uni.showToast({ title: msg.includes('硬约束') ? '硬约束无法满足' : '排课失败', icon: 'none' })
		messages.value.push({ role: 'sys', fromModel: true, text: `排课失败：${msg}` })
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
	padding-bottom: calc(var(--vv-bottom, 0px) + env(safe-area-inset-bottom, 0px));
}
/* #ifdef H5 */
.page {
	height: calc(100dvh - var(--window-top, 44px) - var(--window-bottom, 50px));
	max-height: calc(100dvh - var(--window-top, 44px) - var(--window-bottom, 50px));
}
@supports not (height: 100dvh) {
	.page {
		height: calc(100vh - var(--window-top, 44px) - var(--window-bottom, 50px));
		max-height: calc(100vh - var(--window-top, 44px) - var(--window-bottom, 50px));
	}
}
@media (min-width: 960px) {
	.shell {
		flex-direction: row;
		align-items: stretch;
	}
	.main-col {
		flex: 1;
		min-width: 0;
		display: flex;
		flex-direction: column;
		min-height: 0;
	}
	.side-panel {
		width: 420px;
		flex-shrink: 0;
		border-left: 2rpx solid #e5e6eb;
		border-top: none !important;
		max-height: 100%;
		overflow: auto;
	}
}
/* #endif */
/* #ifndef H5 */
.page { height: 100%; }
/* #endif */
.main-col {
	flex: 1;
	min-height: 0;
	display: flex;
	flex-direction: column;
}
.topbar {
	flex-shrink: 0;
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12rpx;
	padding: 12rpx 20rpx;
	background: #fff;
	border-bottom: 2rpx solid #e5e6eb;
}
.topbar-hint { flex: 1; font-size: 22rpx; color: #86909c; line-height: 1.4; }
.ghost { background: #f2f3f5; color: #4e5969; }
.messages { flex: 1; min-height: 0; padding: 20rpx; }
.msg { max-width: 80%; padding: 16rpx 20rpx; border-radius: 14rpx; margin-bottom: 16rpx; font-size: 27rpx; white-space: pre-wrap; }
.user { background: #2f6fed; color: #fff; margin-left: auto; }
.sys { background: #fff; color: #1d2129; }
.pending {
	background: #f7f8fa;
	color: #86909c;
	border: 2rpx dashed #c9cdd4;
	display: flex;
	align-items: center;
	gap: 10rpx;
}
.pending-dot {
	color: #2f6fed;
	font-size: 20rpx;
	animation: blink 1s step-start infinite;
}
@keyframes blink {
	50% { opacity: 0.2; }
}
.draft { background: #fff; border: 2rpx solid #2f6fed; border-radius: 14rpx; padding: 20rpx; margin-bottom: 16rpx; }
.draft-title { font-size: 24rpx; color: #86909c; margin-bottom: 8rpx; }
.draft-summary { font-size: 28rpx; font-weight: 600; margin-bottom: 10rpx; }
.draft-item { font-size: 26rpx; color: #1d2129; padding: 4rpx 0; }
.draft-questions { margin-top: 10rpx; font-size: 25rpx; color: #ad6800; }
.draft-actions { display: flex; flex-wrap: wrap; gap: 16rpx; margin-top: 16rpx; }
.draft-done { margin-top: 12rpx; color: #389e0d; font-size: 25rpx; }
.locked { flex-shrink: 0; background: #fff; border-top: 2rpx solid #e5e6eb; padding: 16rpx 20rpx; }
.locked-title { font-size: 26rpx; color: #555; }
.locked-item { display: flex; justify-content: space-between; padding: 10rpx 0; font-size: 26rpx; }
.locked-del { color: #cf1322; }
.run { margin: 12rpx 0 4rpx; }
.schedule-panel {
	flex-shrink: 0;
	background: #fff;
	border-top: 2rpx solid #e5e6eb;
}
.panel-head {
	display: flex;
	align-items: center;
	gap: 12rpx;
	padding: 14rpx 20rpx;
}
.panel-title { font-size: 26rpx; font-weight: 600; }
.panel-meta { flex: 1; font-size: 22rpx; color: #86909c; }
.panel-toggle { font-size: 24rpx; color: #2f6fed; }
.panel-body { padding: 0 16rpx 16rpx; }
.panel-warn { font-size: 24rpx; color: #ad6800; margin-bottom: 10rpx; }
.panel-empty { font-size: 24rpx; color: #86909c; padding: 20rpx 0; text-align: center; }
.panel-link { margin-top: 12rpx; }
.inputbar {
	flex-shrink: 0;
	display: flex;
	gap: 12rpx;
	align-items: center;
	padding: 16rpx 20rpx;
	background: #fff;
	border-top: 2rpx solid #e5e6eb;
	position: sticky;
	bottom: 0;
	z-index: 20;
}
.input { flex: 1; background: #f2f3f5; border-radius: 32rpx; padding: 14rpx 28rpx; font-size: 27rpx; }
.send { border-radius: 32rpx; flex-shrink: 0; min-width: 140rpx; }
.small { padding: 0 28rpx; height: 60rpx; line-height: 60rpx; font-size: 26rpx; }
.primary { background: #2f6fed; color: #fff; }
</style>
