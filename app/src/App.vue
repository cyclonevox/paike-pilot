<script>
export default {}
</script>

<style>
/* 强制浅色 UI，避免系统暗色下页面背景透明发黑 */
html,
page {
	color-scheme: light;
}

page,
body,
uni-page-body,
#app {
	background-color: #F8F8F8;
	min-height: 100%;
}

/* uni-app 默认 button 在 H5 上浅灰字+浅灰底，统一 .btn 可读性 */
button.btn,
uni-button.btn {
	display: inline-block;
	margin: 0;
	padding: 0 28rpx;
	line-height: 2.4;
	font-size: 27rpx;
	border-radius: 10rpx;
	background-color: #fff;
	color: #1d2129;
	border: 1px solid #c9cdd4;
	box-sizing: border-box;
}

button.btn::after,
uni-button.btn::after {
	border: none;
}

button.btn.primary,
uni-button.btn.primary {
	background-color: #2f6fed;
	color: #fff;
	border-color: #2f6fed;
}

button.btn.small,
uni-button.btn.small {
	padding: 0 24rpx;
	height: 64rpx;
	line-height: 64rpx;
	font-size: 26rpx;
}

button.btn.primary[disabled],
uni-button.btn.primary[disabled] {
	opacity: 0.55;
	color: #fff;
	background-color: #2f6fed;
}

button.btn:not(.primary)[disabled],
uni-button.btn:not(.primary)[disabled] {
	color: #c9cdd4;
	background-color: #f7f8fa;
	border-color: #e5e6eb;
}
</style>
