# The safety checks worker (llm_chat/services/safety/worker.py): the app's
# image running `flask worker` instead of gunicorn, as its own service, so a
# slow model provider never ties up the web tier and a deploy can't lose a
# check (checks wait in the database). No load balancer: it serves nothing.
# Same secrets and task role as web (the app's database role, the model keys,
# SES for alert emails); not the admin task's database-owner credentials.

resource "aws_cloudwatch_log_group" "worker" {
  name              = "/${var.name}/worker"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.data.arn
}

resource "aws_ecs_task_definition" "worker" {
  family                   = "${var.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.worker_cpu
  memory                   = var.worker_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = var.cpu_architecture
  }

  container_definitions = jsonencode([merge(local.container_common, {
    name    = "worker"
    command = ["python", "-m", "flask", "--app", "llm_chat", "worker"]
    # CLOZE_PROCESS=worker keeps the report scheduler out of this process;
    # CLOZE_IMAGE_TAG is shown with the worker's heartbeat.
    environment = concat(local.container_common.environment, [
      { name = "CLOZE_IMAGE_TAG", value = var.image_tag },
      { name = "CLOZE_PROCESS", value = "worker" },
    ])
    secrets = [for k in sort(keys(local.container_secrets)) : { name = k, valueFrom = local.container_secrets[k] }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.worker.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "worker"
      }
    }
  })])
}

resource "aws_ecs_service" "worker" {
  name            = "worker"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.worker.arn
  desired_count   = var.worker_count
  launch_type     = "FARGATE"

  enable_execute_command = true
  propagate_tags         = "SERVICE"

  network_configuration {
    subnets          = aws_subnet.app[*].id
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = false
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
}
