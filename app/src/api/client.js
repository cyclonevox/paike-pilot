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

export function getBase() {
	const saved = uni.getStorageSync(BASE_KEY)
	if (typeof saved === 'string' && saved.trim()) {
		return saved.replace(/\/+$/, '')
	}
	return DEFAULT_BASE
}

export function setBase(url) {
	const cleaned = (url || '').replace(/\/+$/, '')
	if (cleaned) uni.setStorageSync(BASE_KEY, cleaned)
	else uni.removeStorageSync(BASE_KEY)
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
	createConstraint: (d) => req('POST', '/api/constraints', d),
	bulkConstraints: (list) => req('POST', '/api/constraints/bulk', list),
	updateConstraint: (id, d) => req('PUT', `/api/constraints/${id}`, d),
	deleteConstraint: (id) => req('DELETE', `/api/constraints/${id}`),
	// 设置
	getSettings: () => req('GET', '/api/settings'),
	putSettings: (d) => req('PUT', '/api/settings', d),
	// 对话排课
	chatParse: (message) => req('POST', '/api/chat/parse', { message }),
	// 排课
	runSchedule: (d = {}) => req('POST', '/api/schedule/run', d),
	getSchedule: (params) => req('GET', `/api/schedule?${params}`),
}

export function exportUrl() {
	return getBase() + '/api/export/timetable.xlsx'
}

const WEEK_CN = '一二三四五六日'

export function dayCn(day) {
	return day ? `周${WEEK_CN[day - 1]}` : '每天'
}

// 把约束对象渲染为人类可读中文（与后端约束模型一一对应）
export function describeConstraint(c) {
	const day = dayCn(c.day)
	const span = c.period_start
		? `第${c.period_start}${c.period_end && c.period_end !== c.period_start ? '-' + c.period_end : ''}节`
		: ''
	switch (c.type) {
		case 'teacher_unavailable':
			return `${c.teacher_name || ''} ${day}${span} 不排课`
		case 'class_unavailable':
			return `${c.class_name || ''} ${day}${span} 不排任何课`
		case 'plan_fixed':
			return `${c.class_name || ''}的${c.course_name || ''} 固定在${day}第${c.period_start}节`
		case 'teacher_max_per_day':
			return `${c.teacher_name || ''} 每天最多 ${c.value} 节课`
		default:
			return c.type
	}
}
