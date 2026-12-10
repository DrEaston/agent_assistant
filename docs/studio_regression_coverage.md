# Studio regression coverage

Generated from `tests/studio_regressions.json`. Edit the manifest, then update this table.

| Report | Disposition | Protection |
| ---: | --- | --- |
| #61 | `test` | `tests.test_project_builds.ProjectBuildTests.test_studio_061_answer_starts_a_build_and_the_project_says_so` |
| #63 | `test` | `tests.test_chat_follow_ups.FollowUpTests.test_studio_063_follow_up_continues_the_same_work` |
| #64 | `test` | `tests.test_now_screen.NowTests.test_studio_064_running_builds_show_the_assigned_runner` |
| #65 | `test` | `tests.test_studio.StudioTests.test_studio_065_waiting_without_a_question_returns_to_progress` |
| #66 | `test` | `tests.test_studio.StudioTests.test_studio_066_answer_my_questions_walks_one_at_a_time` |
| #67 | `test` | `tests.test_studio.StudioTests.test_studio_067_priority_and_order` |
| #69 | `test` | `tests.test_always_on.AlwaysOnTests.test_studio_069_reports_first_then_projects_with_three_slots` |
| #71 | `test` | `tests.test_project_builds.OtherRepoBuildTests.test_studio_071_dispatch_url_and_workflow` |
| #72 | `test` | `tests.test_codex_lane.CodexLaneTests.test_studio_072_paused_claude_hands_builds_to_codex_one_at_a_time` |
| #73 | `test` | `tests.test_studio.StudioTests.test_studio_073_build_reply_can_close_a_report_or_ask` |
| #76 | `test` | `tests.test_codex_worker.WorkerTests.test_studio_076_other_repo_build_uses_its_clone_and_dieter_prompt` |
| #77 | `test` | `tests.test_limit_breaker.LimitBreakerTests.test_studio_077_three_fast_failures_hand_work_to_codex` |
| #85 | `test` | `tests.test_held_merges.HeldMergeTests.test_studio_085_merge_is_available_only_after_tests_pass` |
| #86 | `test` | `tests.test_codex_lane.CodexLaneTests.test_studio_086_start_now_uses_claude_and_background_uses_codex` |
| #87 | `test` | `tests.test_chat_page.ChatPageTests.test_studio_087_chat_is_not_a_studio_tab` |
| #88 | `test` | `tests.test_studio.StudioTests.test_studio_088_finished_reports_do_not_stay_in_progress` |
| #89 | `test` | `tests.test_project_builds.OtherRepoBuildTests.test_studio_089_pull_request_state_asks_the_other_repo` |
| #90 | `test` | `tests.test_now_screen.NowTests.test_studio_090_next_up_is_limited_and_done_today_is_plain` |
| #93 | `test` | `tests.test_project_builds.ReplyTests.test_studio_093_reply_handoff_puts_action_in_for_you` |
| #94 | `test` | `tests.test_studio.StudioTests.test_studio_094_now_navigation_and_retired_route` |
| #95 | `test` | `tests.test_assistant.AssistantTests.test_studio_095_todo_link_opens_work_and_drives_notifications` |
| #96 | `test` | `tests.test_capstone.LabelTests.test_studio_096_new_runs_do_not_create_labelling_chore_or_push`<br>`tests.test_capstone.LabelTests.test_capstone_project_shows_automatic_strava_label_breakdown` |
| #99 | `test` | `tests.test_assistant.AssistantTests.test_studio_099_completing_and_reopening_todo_updates_its_notification` |
| #101 | `test` | `tests.test_notify_push.PushPageTests.test_studio_101_notification_click_recovers_from_focus_rejection` |
| #102 | `test` | `tests.test_notify_push.PushTests.test_studio_102_post_sends_push_inside_the_request`<br>`tests.test_notify_push.PushTests.test_studio_102_webpush_marks_interrupting_notifications_urgent` |
| #103 | `test` | `tests.test_studio.StartNowTests.test_studio_103_codex_reply_refreshes_heartbeat_before_picker` |
| #106 | `test` | `tests.test_notify_push.PushPageTests.test_studio_106_notification_click_resolves_urls_on_the_origin` |
| #108 | `test` | `tests.test_runner_handoff.RunnerHandoffTests.test_studio_108_connector_work_waits_for_a_capable_runner` |
| #109 | `test` | `tests.test_studio.StudioTests.test_studio_109_last_answer_goes_to_the_next_for_you_item` |
| #110 | `test` | `tests.test_codex_lane.CodexLaneTests.test_studio_110_claude_waits_when_weekly_usage_is_ahead` |
| #111 | `test` | `tests.test_build_claims.GateTests.test_studio_111_overlapping_build_pauses_and_resumes` |
| #113 | `test` | `tests.test_regressions.RegressionTests.test_studio_113_words_that_mean_it_used_to_work` |
| #114 | `test` | `tests.test_studio.StartNowTests.test_studio_114_held_pull_request_closes_after_merge` |
| #115 | `test` | `tests.test_build_stop_redirect.RouteTests.test_studio_115_build_chat_has_no_ask_dieter_control` |
| #118 | `test` | `tests.test_always_on.AlwaysOnTests.test_studio_118_nothing_to_build_reply_is_not_restarted` |
| #121 | `test` | `tests.test_codex_worker.WorkerTests.test_studio_121_codex_is_found_on_path_or_in_the_desktop_app` |
| #126 | `test` | `tests.test_health_checks.HealthCheckTests.test_studio_126_hourly_runner_leases_skips_and_does_not_replay` |
| #127 | `test` | `tests.test_now_screen.TimelineTests.test_studio_127_timeline_uses_achievement_and_keeps_running_bars_open` |
| #128 | `test` | `tests.test_always_on.AlwaysOnTests.test_studio_128_wrong_repo_reply_is_an_empty_run` |
| #129 | `test` | `tests.test_runner_handoff.RunnerHandoffTests.test_studio_129_terminal_callback_without_reply_closes_the_build` |
| #133 | `test` | `tests.test_health_checks.HealthCheckTests.test_studio_133_diagnostic_reuses_one_incident_then_recovers` |
