"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

固定前缀的部署核验联（/api/deployment）与跨模块业务（/api/business）必须排在
动态资源路由（/api/{module}）之前注册，否则固定路径会被 {module}/{entry_id} 抢先匹配。
"""
from app.routers import business, deployment, resource

ROUTERS = [deployment, business, resource]
