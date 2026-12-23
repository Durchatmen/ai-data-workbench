import { createApp } from 'vue'
import { ElAlert, ElButton, ElDialog, ElDrawer, ElInput, ElTable, ElTableColumn } from 'element-plus'
import 'element-plus/theme-chalk/base.css'
import 'element-plus/theme-chalk/el-alert.css'
import 'element-plus/theme-chalk/el-button.css'
import 'element-plus/theme-chalk/el-dialog.css'
import 'element-plus/theme-chalk/el-drawer.css'
import 'element-plus/theme-chalk/el-input.css'
import 'element-plus/theme-chalk/el-overlay.css'
import 'element-plus/theme-chalk/el-table.css'
import 'element-plus/theme-chalk/el-table-column.css'
import App from './App.vue'
import './style.css'

const app = createApp(App)
// 仅注册工作台实际使用的组件及其样式，减少前端打包体积。
for (const component of [ElAlert, ElButton, ElDialog, ElDrawer, ElInput, ElTable, ElTableColumn]) {
  app.use(component)
}
app.mount('#app')
