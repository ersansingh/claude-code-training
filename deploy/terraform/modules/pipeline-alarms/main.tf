# Implements: T-144, NFR-13, NFR-15, NFR-04, SC-31, SC-05, FR-LIN-01
# Alarms and dashboard of a data-pipeline app (HLSA section 13, security section 13). Most come from
# the app's JSON log events; Fluent Bit puts a line's fields under "log_processed". IAM, secret and
# log-tampering events are alarmed by modules/observability.
locals {
  namespace = "Apps/${var.name}"
  defaults = {
    kind       = ""
    check      = ""
    value      = "1"
    statistic  = "Sum"
    period     = 300
    periods    = 1
    comparison = "GreaterThanOrEqualToThreshold"
    threshold  = 1
    missing    = "notBreaching"
  }
  event_alarms = {
    freshness-check       = { event = "alert", kind = "freshness", description = "Freshness check failed" }
    supplier-file-age     = { event = "alert", kind = "supplier_file_age", description = "A supplier file waits longer than 45 minutes (NFR-02)" }
    gate-blocked          = { event = "alert", kind = "gate_blocked", description = "The quality gate blocked a dataset" }
    redaction-blocked     = { event = "publication_blocked", check = "redaction", description = "Personal data blocked a publication" }
    run-failed            = { event = "alert", kind = "run_failed", description = "A pipeline run or work request failed" }
    cycle-failed          = { event = "cycle_failed", description = "A worker cycle failed" }
    publication-failed    = { event = "publication_failed", description = "A publication failed" }
    supplier-event-failed = { event = "event_failed", description = "A supplier file event failed" }
    quarantined           = { event = "alert", kind = "quarantined", description = "Records were quarantined" }
    volume                = { event = "alert", kind = "volume", description = "Volume outside the band" }
    large-change          = { event = "alert", kind = "large_change", description = "Large change in supplier values" }
    backfill-failed       = { event = "alert", kind = "backfill", description = "A backfill failed" }
    backfill-mismatch     = { event = "alert", kind = "backfill_mismatch", description = "A backfill does not match the source totals" }
    reconciliation        = { event = "alert", kind = "reconciliation", description = "Nightly reconciliation failed" }
    trace-incomplete      = { event = "alert", kind = "trace_incomplete", description = "A trace could not find source objects" }
    digest-mismatch       = { event = "digest_mismatch", description = "Provenance records differ from their digest (SC-23)" }
    alert-send-failed     = { event = "alert_send_failed", description = "An alert could not be sent" }
    provenance-failed     = { event = "provenance_failed", description = "Provenance could not be stored" }
    access-denials        = { event = "access_denied", comparison = "GreaterThanThreshold", threshold = 10, description = "More than 10 role denials in 5 minutes (SC-31)" }
    denial-spike-per-user = { event = "alert", kind = "access_denials", description = "Repeated denials of one user" }
    refused-requests      = { event = "alert", kind = "request_refused", description = "The broker refused a raw access request" }
    retrievals            = { event = "retrieval_requested", period = 86400, comparison = "GreaterThanThreshold", threshold = var.daily_retrieval_limit, description = "Supplier files retrieved above the daily limit (SC-31)" }
    grounding-rejected    = { event = "grounding_rejected", comparison = "GreaterThanThreshold", threshold = 5, description = "Answers rejected by grounding" }
    redaction-hit         = { event = "redaction_hit", description = "Personal data was masked in input (SC-05)" }
    wrong-answers         = { event = "answer_marked_wrong", period = 3600, comparison = "GreaterThanThreshold", threshold = 3, description = "Answers marked wrong (AI quality)" }
    answer-p95            = { event = "answer_latency", value = "$.log_processed.latency_ms", statistic = "p95", periods = 3, comparison = "GreaterThanThreshold", threshold = 10000, description = "Answer p95 above 10 s (NFR-04)" }
    model-spend-80        = { event = "month_to_date_cost_usd", value = "$.log_processed.cost_usd", statistic = "Maximum", period = 3600, threshold = var.budget_monthly_usd * 0.8, description = "Model spend reached 80% of the monthly budget (NFR-15)" }
    retention-job-missing = { event = "retention_removed", period = 86400, periods = 2, comparison = "LessThanThreshold", missing = "breaching", description = "The retention job has not run for two days" }
    worker-heartbeat      = { event = "worker_heartbeat", periods = 3, comparison = "LessThanThreshold", missing = "breaching", description = "No clean worker cycle for 15 minutes: dead, hung or crash-looping (NFR-13)" }
    digest-job-missing    = { event = "digest_written", period = 86400, periods = 2, comparison = "LessThanThreshold", missing = "breaching", description = "The daily digest has not been written for two days" }
  }
  alarms = { for k, v in local.event_alarms : k => merge(local.defaults, v) }
  base   = "$.kubernetes.namespace_name = \"${var.app}\" && $.log_processed.event"
}

resource "aws_cloudwatch_log_metric_filter" "this" {
  for_each       = local.alarms
  name           = "${var.name}-${each.key}"
  log_group_name = var.application_log_group
  pattern = join("", [
    "{ ${local.base} = \"${each.value.event}\"",
    each.value.kind == "" ? "" : " && $.log_processed.kind = \"${each.value.kind}\"",
    each.value.check == "" ? "" : " && $.log_processed.check = \"${each.value.check}\"",
    " }",
  ])
  metric_transformation {
    name      = each.key
    namespace = local.namespace
    value     = each.value.value
  }
}

resource "aws_cloudwatch_metric_alarm" "this" {
  for_each            = local.alarms
  alarm_name          = "${var.name}-${each.key}"
  alarm_description   = each.value.description
  namespace           = local.namespace
  metric_name         = each.key
  statistic           = each.value.statistic == "p95" ? null : each.value.statistic
  extended_statistic  = each.value.statistic == "p95" ? "p95" : null
  period              = each.value.period
  evaluation_periods  = each.value.periods
  comparison_operator = each.value.comparison
  threshold           = each.value.threshold
  treat_missing_data  = each.value.missing
  alarm_actions       = [var.alarm_topic_arn]
  depends_on          = [aws_cloudwatch_log_metric_filter.this]
}

# --- Watermark age, one series per dataset (NFR-01) ---
# One shared series would sit in ALARM for any idle table and so never notify a later breach elsewhere.
resource "aws_cloudwatch_log_metric_filter" "freshness" {
  name           = "${var.name}-freshness"
  log_group_name = var.application_log_group
  pattern        = "{ ${local.base} = \"watermark_age_minutes\" }"
  metric_transformation {
    name       = "freshness"
    namespace  = local.namespace
    value      = "$.log_processed.count"
    dimensions = { Dataset = "$.log_processed.dataset" }
  }
}

resource "aws_cloudwatch_metric_alarm" "freshness" {
  for_each            = var.freshness_minutes
  alarm_name          = "${var.name}-${each.key}-freshness"
  alarm_description   = "${each.key}: no change newer than ${each.value} minutes, source idle or delayed (NFR-01)"
  namespace           = local.namespace
  metric_name         = "freshness"
  dimensions          = { Dataset = each.key }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = each.value
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alarm_topic_arn]
  depends_on          = [aws_cloudwatch_log_metric_filter.freshness]
}

# --- API errors as a share of questions ---
resource "aws_cloudwatch_log_metric_filter" "questions" {
  for_each       = { QuestionsAnswered = "answer_recorded", QuestionsFailed = "question_failed" }
  name           = "${var.name}-${each.key}"
  log_group_name = var.application_log_group
  pattern        = "{ ${local.base} = \"${each.value}\" }"
  metric_transformation {
    name          = each.key
    namespace     = local.namespace
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_metric_alarm" "question_errors" {
  alarm_name          = "${var.name}-question-error-rate"
  alarm_description   = "More than 5% of questions failed over 15 minutes"
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0.05
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alarm_topic_arn]
  metric_query {
    id          = "rate"
    expression  = "IF(answered + failed > 0, failed / (answered + failed), 0)"
    return_data = true
  }
  metric_query {
    id = "answered"
    metric {
      metric_name = "QuestionsAnswered"
      namespace   = local.namespace
      period      = 900
      stat        = "Sum"
    }
  }
  metric_query {
    id = "failed"
    metric {
      metric_name = "QuestionsFailed"
      namespace   = local.namespace
      period      = 900
      stat        = "Sum"
    }
  }
  depends_on = [aws_cloudwatch_log_metric_filter.questions]
}

# --- Queue, replication and raw access ---
resource "aws_cloudwatch_metric_alarm" "dead_letters" {
  alarm_name          = "${var.name}-dead-letters"
  alarm_description   = "Supplier events in the dead-letter queue"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = var.dead_letter_queue_name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alarm_topic_arn]
}

resource "aws_cloudwatch_metric_alarm" "queue_age" {
  alarm_name          = "${var.name}-intake-queue-age"
  alarm_description   = "A supplier file event has waited over 15 minutes: the worker is not consuming"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = var.intake_queue_name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = 900
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alarm_topic_arn]
}

resource "aws_cloudwatch_metric_alarm" "dms_latency" {
  for_each            = var.dms_task_ids
  alarm_name          = "${var.name}-${each.key}-dms-latency"
  alarm_description   = "DMS source latency above 5 minutes, or no data (task stopped)"
  namespace           = "AWS/DMS"
  metric_name         = "CDCLatencySource"
  dimensions          = { ReplicationInstanceIdentifier = var.dms_instance_id, ReplicationTaskIdentifier = each.value }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 3
  comparison_operator = "GreaterThanThreshold"
  threshold           = 300
  treat_missing_data  = "breaching"
  alarm_actions       = [var.alarm_topic_arn]
}

resource "aws_cloudwatch_log_metric_filter" "raw_access" {
  for_each = {
    role = join("", concat(
      ["{ ($.eventSource = \"s3.amazonaws.com\") && ($.requestParameters.bucketName = \"${var.raw_bucket_name}\")"],
      [for r in var.raw_principals : " && ($.userIdentity.sessionContext.sessionIssuer.userName != \"${r}\")"],
      [" }"],
    ))
    user = "{ ($.eventSource = \"s3.amazonaws.com\") && ($.requestParameters.bucketName = \"${var.raw_bucket_name}\") && (($.userIdentity.type = \"IAMUser\") || ($.userIdentity.type = \"Root\")) }"
  }
  name           = "${var.name}-raw-access-${each.key}"
  log_group_name = var.trail_log_group
  pattern        = each.value
  metric_transformation {
    name      = "RawUnlistedPrincipal"
    namespace = local.namespace
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "raw_access" {
  alarm_name          = "${var.name}-raw-unlisted-principal"
  alarm_description   = "SC-31: raw objects touched by a principal that is not listed"
  namespace           = local.namespace
  metric_name         = "RawUnlistedPrincipal"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alarm_topic_arn]
  depends_on          = [aws_cloudwatch_log_metric_filter.raw_access]
}

data "aws_region" "current" {}

resource "aws_cloudwatch_dashboard" "this" {
  dashboard_name = var.name
  dashboard_body = jsonencode({
    widgets = concat([{
      type   = "metric"
      x      = 0
      y      = ceil(length(local.alarms) / 3) * 6
      width  = 24
      height = 6
      properties = {
        title   = "freshness"
        region  = data.aws_region.current.region
        stat    = "Maximum"
        period  = 300
        metrics = [for d in keys(var.freshness_minutes) : [local.namespace, "freshness", "Dataset", d]]
      }
      }], [for i, k in keys(local.alarms) : {
      type   = "metric"
      x      = (i % 3) * 8
      y      = floor(i / 3) * 6
      width  = 8
      height = 6
      properties = {
        title   = k
        region  = data.aws_region.current.region
        stat    = local.alarms[k].statistic
        period  = local.alarms[k].period
        metrics = [[local.namespace, k]]
      }
    }])
  })
}
