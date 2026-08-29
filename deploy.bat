@echo off
echo ============================================
echo Agent-Zs 部署脚本（A2A 5 服务版）
echo ============================================
echo.
echo 注意：本脚本会：
echo   1. 上传 A2A 共享包 + 5 个服务代码到 /opt/agent-zs/
echo   2. 重建并重启 agent-zs 容器（既有生产容器会被替换）
echo   3. **不**自动启动 4 个新 worker agent 容器
echo      （需手动 docker compose -f docker-compose.a2a.yml up -d --build）
echo.
echo ============================================

echo [1/6] 上传 A2A 共享包...
scp shared/__init__.py root@172.177.3.43:/opt/agent-zs/shared/__init__.py
scp shared/a2a/__init__.py root@172.177.3.43:/opt/agent-zs/shared/a2a/__init__.py
scp shared/a2a/protocol.py root@172.177.3.43:/opt/agent-zs/shared/a2a/protocol.py
scp shared/a2a/jsonrpc.py root@172.177.3.43:/opt/agent-zs/shared/a2a/jsonrpc.py
scp shared/a2a/errors.py root@172.177.3.43:/opt/agent-zs/shared/a2a/errors.py
scp shared/a2a/transport.py root@172.177.3.43:/opt/agent-zs/shared/a2a/transport.py
scp shared/a2a/auth.py root@172.177.3.43:/opt/agent-zs/shared/a2a/auth.py
scp shared/a2a/registry.py root@172.177.3.43:/opt/agent-zs/shared/a2a/registry.py
scp shared/ota/__init__.py root@172.177.3.43:/opt/agent-zs/shared/ota/__init__.py
scp shared/ota/tripsim_client.py root@172.177.3.43:/opt/agent-zs/shared/ota/tripsim_client.py
scp shared/ota/error_codes.py root@172.177.3.43:/opt/agent-zs/shared/ota/error_codes.py
scp shared/ota/city_codes.py root@172.177.3.43:/opt/agent-zs/shared/ota/city_codes.py

echo [2/6] 上传 ota-coordinator 服务代码...
scp services/__init__.py root@172.177.3.43:/opt/agent-zs/services/__init__.py
scp services/ota_coordinator/__init__.py root@172.177.3.43:/opt/agent-zs/services/ota_coordinator/__init__.py
scp services/ota_coordinator/main.py root@172.177.3.43:/opt/agent-zs/services/ota_coordinator/main.py
scp services/ota_coordinator/capability_router.py root@172.177.3.43:/opt/agent-zs/services/ota_coordinator/capability_router.py
scp services/ota_coordinator/a2a_dispatcher.py root@172.177.3.43:/opt/agent-zs/services/ota_coordinator/a2a_dispatcher.py
scp services/ota_coordinator/langgraph_orchestrator.py root@172.177.3.43:/opt/agent-zs/services/ota_coordinator/langgraph_orchestrator.py
scp services/ota_coordinator/plan_store.py root@172.177.3.43:/opt/agent-zs/services/ota_coordinator/plan_store.py
scp services/ota_coordinator/Dockerfile root@172.177.3.43:/opt/agent-zs/services/ota_coordinator/Dockerfile
scp services/ota_coordinator/requirements.txt root@172.177.3.43:/opt/agent-zs/services/ota_coordinator/requirements.txt

echo [3/6] 上传 planner-agent 服务代码...
scp services/planner_agent/__init__.py root@172.177.3.43:/opt/agent-zs/services/planner_agent/__init__.py
scp services/planner_agent/main.py root@172.177.3.43:/opt/agent-zs/services/planner_agent/main.py
scp services/planner_agent/plan_ir.py root@172.177.3.43:/opt/agent-zs/services/planner_agent/plan_ir.py
scp services/planner_agent/plan_validator.py root@172.177.3.43:/opt/agent-zs/services/planner_agent/plan_validator.py
scp services/planner_agent/plan_generator.py root@172.177.3.43:/opt/agent-zs/services/planner_agent/plan_generator.py
scp services/planner_agent/a2a_server.py root@172.177.3.43:/opt/agent-zs/services/planner_agent/a2a_server.py
scp services/planner_agent/registry_client.py root@172.177.3.43:/opt/agent-zs/services/planner_agent/registry_client.py
scp services/planner_agent/agent_card.json root@172.177.3.43:/opt/agent-zs/services/planner_agent/agent_card.json
scp services/planner_agent/Dockerfile root@172.177.3.43:/opt/agent-zs/services/planner_agent/Dockerfile
scp services/planner_agent/requirements.txt root@172.177.3.43:/opt/agent-zs/services/planner_agent/requirements.txt

echo [4/6] 上传 worker agent 服务代码（flight / train / hotel）...
scp services/flight_agent/__init__.py root@172.177.3.43:/opt/agent-zs/services/flight_agent/__init__.py
scp services/flight_agent/main.py root@172.177.3.43:/opt/agent-zs/services/flight_agent/main.py
scp services/flight_agent/flight_service.py root@172.177.3.43:/opt/agent-zs/services/flight_agent/flight_service.py
scp services/flight_agent/a2a_server.py root@172.177.3.43:/opt/agent-zs/services/flight_agent/a2a_server.py
scp services/flight_agent/registry_client.py root@172.177.3.43:/opt/agent-zs/services/flight_agent/registry_client.py
scp services/flight_agent/agent_card.json root@172.177.3.43:/opt/agent-zs/services/flight_agent/agent_card.json
scp services/flight_agent/Dockerfile root@172.177.3.43:/opt/agent-zs/services/flight_agent/Dockerfile
scp services/flight_agent/requirements.txt root@172.177.3.43:/opt/agent-zs/services/flight_agent/requirements.txt

scp services/train_agent/__init__.py root@172.177.3.43:/opt/agent-zs/services/train_agent/__init__.py
scp services/train_agent/main.py root@172.177.3.43:/opt/agent-zs/services/train_agent/main.py
scp services/train_agent/train_service.py root@172.177.3.43:/opt/agent-zs/services/train_agent/train_service.py
scp services/train_agent/a2a_server.py root@172.177.3.43:/opt/agent-zs/services/train_agent/a2a_server.py
scp services/train_agent/registry_client.py root@172.177.3.43:/opt/agent-zs/services/train_agent/registry_client.py
scp services/train_agent/agent_card.json root@172.177.3.43:/opt/agent-zs/services/train_agent/agent_card.json
scp services/train_agent/Dockerfile root@172.177.3.43:/opt/agent-zs/services/train_agent/Dockerfile
scp services/train_agent/requirements.txt root@172.177.3.43:/opt/agent-zs/services/train_agent/requirements.txt

scp services/hotel_agent/__init__.py root@172.177.3.43:/opt/agent-zs/services/hotel_agent/__init__.py
scp services/hotel_agent/main.py root@172.177.3.43:/opt/agent-zs/services/hotel_agent/main.py
scp services/hotel_agent/hotel_service.py root@172.177.3.43:/opt/agent-zs/services/hotel_agent/hotel_service.py
scp services/hotel_agent/a2a_server.py root@172.177.3.43:/opt/agent-zs/services/hotel_agent/a2a_server.py
scp services/hotel_agent/registry_client.py root@172.177.3.43:/opt/agent-zs/services/hotel_agent/registry_client.py
scp services/hotel_agent/agent_card.json root@172.177.3.43:/opt/agent-zs/services/hotel_agent/agent_card.json
scp services/hotel_agent/Dockerfile root@172.177.3.43:/opt/agent-zs/services/hotel_agent/Dockerfile
scp services/hotel_agent/requirements.txt root@172.177.3.43:/opt/agent-zs/services/hotel_agent/requirements.txt

echo [4.5/6] 上传 booking-service 服务代码...
scp services/booking_service/__init__.py root@172.177.3.43:/opt/agent-zs/services/booking_service/__init__.py
scp services/booking_service/main.py root@172.177.3.43:/opt/agent-zs/services/booking_service/main.py
scp services/booking_service/a2a_server.py root@172.177.3.43:/opt/agent-zs/services/booking_service/a2a_server.py
scp services/booking_service/booking_service.py root@172.177.3.43:/opt/agent-zs/services/booking_service/booking_service.py
scp services/booking_service/idempotency_store.py root@172.177.3.43:/opt/agent-zs/services/booking_service/idempotency_store.py
scp services/booking_service/registry_client.py root@172.177.3.43:/opt/agent-zs/services/booking_service/registry_client.py
scp services/booking_service/agent_card.json root@172.177.3.43:/opt/agent-zs/services/booking_service/agent_card.json
scp services/booking_service/Dockerfile root@172.177.3.43:/opt/agent-zs/services/booking_service/Dockerfile
scp services/booking_service/requirements.txt root@172.177.3.43:/opt/agent-zs/services/booking_service/requirements.txt

echo [5/6] 上传原有代码（兼容既有容器，确保 /api/v1/admin/agents 等接口可用）...
scp requirements.txt root@172.177.3.43:/opt/agent-zs/requirements.txt
scp app/orchestrator/planner.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/planner.py
scp app/orchestrator/orchestrator.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/orchestrator.py
scp app/orchestrator/langgraph_flow.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/langgraph_flow.py
scp app/orchestrator/capability_registry.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/capability_registry.py
scp app/routers/frontend.py root@172.177.3.43:/opt/agent-zs/app/routers/frontend.py
scp app/routers/query.py root@172.177.3.43:/opt/agent-zs/app/routers/query.py
scp app/routers/admin_config.py root@172.177.3.43:/opt/agent-zs/app/routers/admin_config.py
scp app/models/schemas.py root@172.177.3.43:/opt/agent-zs/app/models/schemas.py
scp app/security/__init__.py root@172.177.3.43:/opt/agent-zs/app/security/__init__.py
scp app/security/crypto.py root@172.177.3.43:/opt/agent-zs/app/security/crypto.py
scp app/security/auth_service.py root@172.177.3.43:/opt/agent-zs/app/security/auth_service.py
scp app/config_center/__init__.py root@172.177.3.43:/opt/agent-zs/app/config_center/__init__.py
scp app/config_center/cache.py root@172.177.3.43:/opt/agent-zs/app/config_center/cache.py
scp app/config_center/service.py root@172.177.3.43:/opt/agent-zs/app/config_center/service.py
scp app/tools/database_tool.py root@172.177.3.43:/opt/agent-zs/app/tools/database_tool.py
scp app/tools/embedding.py root@172.177.3.43:/opt/agent-zs/app/tools/embedding.py
scp app/tools/report_templates.py root@172.177.3.43:/opt/agent-zs/app/tools/report_templates.py
scp app/tools/registry.py root@172.177.3.43:/opt/agent-zs/app/tools/registry.py
scp app/tools/follow_up_router.py root@172.177.3.43:/opt/agent-zs/app/tools/follow_up_router.py
scp app/tools/time_tool.py root@172.177.3.43:/opt/agent-zs/app/tools/time_tool.py
scp app/tools/weather_tool.py root@172.177.3.43:/opt/agent-zs/app/tools/weather_tool.py
scp app/db/schema.py root@172.177.3.43:/opt/agent-zs/app/db/schema.py
scp app/agents/report_agent.py root@172.177.3.43:/opt/agent-zs/app/agents/report_agent.py
scp app/memory/extractor.py root@172.177.3.43:/opt/agent-zs/app/memory/extractor.py
scp app/memory/ota_draft_memory.py root@172.177.3.43:/opt/agent-zs/app/memory/ota_draft_memory.py
scp app/runtime/engine.py root@172.177.3.43:/opt/agent-zs/app/runtime/engine.py
scp app/main.py root@172.177.3.43:/opt/agent-zs/app/main.py
scp app/config.py root@172.177.3.43:/opt/agent-zs/app/config.py
scp app/routers/auth.py root@172.177.3.43:/opt/agent-zs/app/routers/auth.py
scp app/routers/admin.py root@172.177.3.43:/opt/agent-zs/app/routers/admin.py
scp app/routers/sessions.py root@172.177.3.43:/opt/agent-zs/app/routers/sessions.py
scp app/agents/data_agent.py root@172.177.3.43:/opt/agent-zs/app/agents/data_agent.py
scp app/agents/knowledge_agent.py root@172.177.3.43:/opt/agent-zs/app/agents/knowledge_agent.py
scp app/services/__init__.py root@172.177.3.43:/opt/agent-zs/app/services/__init__.py
scp app/services/session_service.py root@172.177.3.43:/opt/agent-zs/app/services/session_service.py
scp app/services/agent_registry.py root@172.177.3.43:/opt/agent-zs/app/services/agent_registry.py
scp app/services/ota_coordinator_client.py root@172.177.3.43:/opt/agent-zs/app/services/ota_coordinator_client.py
scp app/gateway/auth.py root@172.177.3.43:/opt/agent-zs/app/gateway/auth.py
scp app/gateway/rate_limit.py root@172.177.3.43:/opt/agent-zs/app/gateway/rate_limit.py
scp app/agent/llm_client.py root@172.177.3.43:/opt/agent-zs/app/agent/llm_client.py

echo [5.25/6] 上传五阶段改造新增模块（TripContext / Saga / 引用解析 / 仓储）...
scp app/orchestrator/capability_handlers.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/capability_handlers.py
scp app/orchestrator/capability_schema.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/capability_schema.py
scp app/orchestrator/execution_trace.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/execution_trace.py
scp app/orchestrator/trip_context.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/trip_context.py
scp app/orchestrator/trip_orchestrator.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/trip_orchestrator.py
scp app/orchestrator/reference_resolver.py root@172.177.3.43:/opt/agent-zs/app/orchestrator/reference_resolver.py
scp app/services/business_trip_service.py root@172.177.3.43:/opt/agent-zs/app/services/business_trip_service.py
scp app/services/trip_context_repository.py root@172.177.3.43:/opt/agent-zs/app/services/trip_context_repository.py
scp app/services/idempotency_repository.py root@172.177.3.43:/opt/agent-zs/app/services/idempotency_repository.py
scp app/services/ota/__init__.py root@172.177.3.43:/opt/agent-zs/app/services/ota/__init__.py
scp app/services/ota/error_codes.py root@172.177.3.43:/opt/agent-zs/app/services/ota/error_codes.py
scp scripts/migrate_trip_context.sql root@172.177.3.43:/opt/agent-zs/scripts/migrate_trip_context.sql
scp scripts/migrate_ota_mirror.sql root@172.177.3.43:/opt/agent-zs/scripts/migrate_ota_mirror.sql

echo [5.5/6] 上传新 docker-compose 文件...
scp docker-compose.a2a.yml root@172.177.3.43:/opt/agent-zs/docker-compose.a2a.yml
scp docker-compose.yml root@172.177.3.43:/opt/agent-zs/docker-compose.yml

echo [6/6] 重建既有 agent-zs 容器（保留原服务名 / 端口）...
ssh root@172.177.3.43 "cd /opt/agent-zs && docker compose up -d --build agent-zs"

echo [7/7] 启动 6 个 A2A worker 容器（ota-coordinator / planner / flight / train / hotel / booking）...
ssh root@172.177.3.43 "cd /opt/agent-zs && docker network create agent_zs_net 2>/dev/null || true && docker network connect agent_zs_net agent-zs 2>/dev/null || true && docker compose -f docker-compose.a2a.yml up -d --build"

echo ============================================
echo 部署完成（agent-zs + 6 个 A2A worker 容器已启动）
echo ============================================
echo.
echo 【启动后 verify】
echo   curl http://localhost:8001/api/v1/admin/agents                        # Registry 应返回 6 个 agent
echo   curl http://localhost:8005/healthz                                    # ota-coordinator
echo   curl http://localhost:8006/healthz                                    # booking-service
echo   curl http://localhost:8002/healthz                                    # flight-agent
echo   curl http://localhost:8003/healthz                                    # train-agent
echo   curl http://localhost:8004/healthz                                    # hotel-agent
echo.
echo 【回滚】
echo   ssh root@172.177.3.43 "cd /opt/agent-zs && docker compose -f docker-compose.a2a.yml down"
echo   （既有 agent-zs 容器独立，不受影响）
echo ============================================