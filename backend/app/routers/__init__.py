"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

施肥结算专用路由包含 /api/fert-* 与 /api/fertilizer/... 等更具体的路径，
必须排在通用 ``/api/{module}``  catch-all 资源路由之前注册，否则单段路径
（如 /api/fert-slots）会被当成未知模块 key 截获。
"""
from __future__ import annotations

from app.routers import fertilizer_settlement, resource

ROUTERS = [fertilizer_settlement, resource]
