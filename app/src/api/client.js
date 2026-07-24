// 后端 API 封装。所有 /api 路径集中在本文件，
// harness/check_frontend.sh 会把这些路径与后端路由契约比对（防前后端漂移）。
const BASE_KEY = 'paike_base_url'
// H5：默认同源（开发 vite 反代 / CI nginx 反代）；小程序/App 默认本机后端
// #ifdef H5
const DEFAULT_BASE = ''
// #endif
// #ifndef H5
const DEFAULT_BASE = 'http://localhost:8000'
// #endif

function isLoopbackHost(host) {
	return !host || host === 'localhost' || host === '127.0.0.1' || host === '::1'
}

function isLoopbackBase(url) {
	if (!url) return true
	try {
		const u = new URL(url, 'http://localhost')
		return isLoopbackHost(u.hostname)
	} catch {
		return false
	}
}

/** H5 手机局域网：localStorage 里若残留 localhost，会指到手机自己，数据全挂。 */
function resolveBase(raw) {
	const cleaned = (raw || '').replace(/\/+$/, '')
	// #ifdef H5
	if (typeof window !== 'undefined') {
		const pageHost = window.location.hostname
		// 用局域网 IP/域名打开页面时，强制丢掉 loopback 基址 → 走同源 /api（vite/nginx 反代）
		if (!isLoopbackHost(pageHost) && isLoopbackBase(cleaned)) {
			if (cleaned) {
				try { uni.removeStorageSync(BASE_KEY) } catch (_) { /* ignore */ }
			}
			return ''
		}
	}
	// #endif
	return cleaned || DEFAULT_BASE
}

export function getBase() {
	const saved = uni.getStorageSync(BASE_KEY)
	const raw = typeof saved === 'string' && saved.trim() ? saved.trim() : ''
	return resolveBase(raw)
}

export function setBase(url) {
	const cleaned = (url || '').replace(/\/+$/, '')
	if (cleaned) uni.setStorageSync(BASE_KEY, cleaned)
	else uni.removeStorageSync(BASE_KEY)
}

/** 设置页提示用：当前实际会打到哪里 */
export function describeBase() {
	const b = getBase()
	if (!b) {
		// #ifdef H5
		if (typeof window !== 'undefined') {
			return `同源 ${window.location.origin}/api`
		}
		// #endif
		return '同源 /api'
	}
	return b
}

function req(method, path, data) {
	return new Promise((resolve, reject) => {
		uni.request({
			url: getBase() + path,
			method,
			data,
			success: (r) => {
				if (r.statusCode >= 400) {
					reject(new Error((r.data && r.data.detail) || `HTTP ${r.statusCode}`))
				} else {
					resolve(r.data)
				}
			},
			fail: () => reject(new Error('无法连接后端服务，请到「设置」检查服务地址')),
		})
	})
}

export const api = {
	health: () => req('GET', '/api/health'),
	summary: () => req('GET', '/api/meta/summary'),
	entityCatalog: () => req('GET', '/api/meta/entities'),
	viewCatalog: () => req('GET', '/api/meta/views'),
	// 老师
	listTeachers: () => req('GET', '/api/teachers'),
	createTeacher: (d) => req('POST', '/api/teachers', d),
	updateTeacher: (id, d) => req('PUT', `/api/teachers/${id}`, d),
	deleteTeacher: (id) => req('DELETE', `/api/teachers/${id}`),
	// 班级
	listClasses: () => req('GET', '/api/classes'),
	createClass: (d) => req('POST', '/api/classes', d),
	updateClass: (id, d) => req('PUT', `/api/classes/${id}`, d),
	deleteClass: (id) => req('DELETE', `/api/classes/${id}`),
	// 课程
	listCourses: () => req('GET', '/api/courses'),
	createCourse: (d) => req('POST', '/api/courses', d),
	updateCourse: (id, d) => req('PUT', `/api/courses/${id}`, d),
	deleteCourse: (id) => req('DELETE', `/api/courses/${id}`),
	// 授课计划
	listPlans: () => req('GET', '/api/plans'),
	createPlan: (d) => req('POST', '/api/plans', d),
	updatePlan: (id, d) => req('PUT', `/api/plans/${id}`, d),
	deletePlan: (id) => req('DELETE', `/api/plans/${id}`),
	// 约束
	listConstraints: () => req('GET', '/api/constraints'),
	constraintCatalog: () => req('GET', '/api/constraints/catalog'),
	createConstraint: (d) => req('POST', '/api/constraints', d),
	bulkConstraints: (list) => req('POST', '/api/constraints/bulk', list),
	updateConstraint: (id, d) => req('PUT', `/api/constraints/${id}`, d),
	deleteConstraint: (id) => req('DELETE', `/api/constraints/${id}`),
	// 工具总线
	listTools: () => req('GET', '/api/tools'),
	toolsPlan: (d) => req('POST', '/api/tools/plan', d),
	toolsCommit: (d) => req('POST', '/api/tools/commit', d),
	// 设置
	getSettings: () => req('GET', '/api/settings'),
	putSettings: (d) => req('PUT', '/api/settings', d),
	// 对话排课（history：本页会话的先前 user/assistant 文本，无服务端 session）
	chatParse: (message, history = []) =>
		req('POST', '/api/chat/parse', { message, history }),
	// 排课
	runSchedule: (d = {}) => req('POST', '/api/schedule/run', d),
	listScheduleRuns: () => req('GET', '/api/schedule/runs'),
	revertSchedule: (run_id) => req('POST', '/api/schedule/revert', { run_id }),
	getSchedule: (params) => req('GET', `/api/schedule?${params}`),
}

export function exportUrl() {
	return getBase() + '/api/export/timetable.xlsx'
}

const WEEK_CN = '一二三四五六日'

export function dayCn(day) {
	return day ? `周${WEEK_CN[day - 1]}` : '每天'
}

function _relScopeHint(c) {
	const bits = []
	const p = c.payload || {}
	if (p.course_ids && p.course_ids.length) bits.push('限课程')
	if (p.class_ids && p.class_ids.length) bits.push('限班级')
	if (p.plan_ids && p.plan_ids.length) bits.push('限计划')
	if (c.period_start != null) {
		const day = dayCn(c.day)
		const span = `第${c.period_start}${c.period_end && c.period_end !== c.period_start ? '-' + c.period_end : ''}节`
		bits.push(`${day}${span}`)
	}
	return bits.length ? `（${bits.join('·')}）` : '（全课表）'
}

// 把约束对象渲染为人类可读中文（与后端约束模型一一对应）
export function describeConstraint(c) {
	const day = dayCn(c.day)
	const span = c.period_start
		? `第${c.period_start}${c.period_end && c.period_end !== c.period_start ? '-' + c.period_end : ''}节`
		: ''
	const course = c.course_label || c.course_name || ''
	const groupNames = (c.teacher_names && c.teacher_names.length)
		? c.teacher_names.join('、')
		: ((c.payload && c.payload.teacher_ids) || []).join(',')
	switch (c.type) {
		case 'teacher_unavailable':
			return `${c.teacher_name || ''} ${day}${span} 不排课`
		case 'class_unavailable':
			return `${c.class_name || ''} ${day}${span} 不排任何课`
		case 'plan_fixed':
			return `${c.class_name || ''}的${course} 固定在${day}第${c.period_start}节`
		case 'teacher_max_per_day':
			return `${c.teacher_name || ''} 每天最多 ${c.value} 节课`
		case 'course_unavailable':
			return c.class_name
				? `${c.class_name}的${course} ${day}${span} 不排`
				: `${course} ${day}${span} 不排`
		case 'teachers_same_slot':
			return `${groupNames || '多位老师'} 同堂${_relScopeHint(c)}`
		case 'teachers_mutex':
			return `${groupNames || '多位老师'} 互斥${_relScopeHint(c)}`
		default:
			return c.type
	}
}

const TOOL_LABELS = {
	upsert_constraint: '添加约束',
	upsert_teacher: '添加/更新老师',
	upsert_class: '添加/更新班级',
	upsert_course: '添加/更新课程',
	upsert_plan: '添加/更新授课计划',
	delete_teacher: '删除老师',
	delete_class: '删除班级',
	delete_course: '删除课程',
	delete_plan: '删除授课计划',
	delete_constraint: '删除约束',
	run_schedule: '执行排课',
	revert_schedule: '回退课表版本',
}

/** 工具草案 → 人类可读一行 */
export function describeToolDraft(d) {
	if (!d || !d.name) return ''
	const a = d.args || {}
	const label = TOOL_LABELS[d.name] || d.name
	if (d.name === 'upsert_constraint') {
		return `${label}：${describeConstraint(a)}`
	}
	if (d.name.startsWith('upsert_')) {
		const bits = [a.name, a.grade, a.subject, a.weekly_count != null ? `每周${a.weekly_count}节` : '']
			.filter(Boolean)
		if (a.class_id || a.course_id || a.teacher_id) {
			bits.push(`班#${a.class_id || '?'} 课#${a.course_id || '?'} 师#${a.teacher_id || '?'}`)
		}
		return `${label}${bits.length ? '：' + bits.join(' · ') : ''}`
	}
	if (d.name.startsWith('delete_')) {
		return `${label}：id=${a.id}`
	}
	if (d.name === 'revert_schedule') return `${label}：${a.run_id || ''}`
	return label
}

/** 统一写路径：经 tools/commit（与对话确认卡同源） */
export async function commitDrafts(drafts) {
	const r = await api.toolsCommit({ drafts })
	if (!r || !r.ok) {
		const err = ((r && r.results) || []).find((x) => !x.ok)
		throw new Error((err && err.error) || '提交失败')
	}
	return r
}

export function writeViaTool(name, args) {
	return commitDrafts([{ name, args }])
}
