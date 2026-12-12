# Studio regression coverage

Generated from `tests/studio_regressions.json`. Edit the manifest, then update this table.

| Report | Disposition | Protection |
| ---: | --- | --- |
| #7 | `test` | `tests.test_trainer_coach.CoachStoreTests.test_studio_007_coach_can_access_and_assign_an_opted_in_athlete` |
| #9 | `test` | `tests.test_app_issue_menu.AppIssueMenuTests.test_studio_009_report_issue_lives_in_each_app_hamburger` |
| #10 | `test` | `tests.test_trainer_coach.CoachStoreTests.test_studio_010_only_a_linked_coach_can_send_and_either_side_can_stop` |
| #11 | `not_behavior` | The resubmit control belonged to the retired Codex-plan pipeline; Studio now builds through chat and pull requests. |
| #12 | `test` | `tests.test_app_issue_menu.AppIssueMenuTests.test_studio_012_kitchen_issue_link_uses_shared_app_menu` |
| #13 | `test` | `tests.test_app_issue_menu.AppIssueMenuTests.test_studio_013_every_app_uses_the_shared_issue_menu` |
| #14 | `not_behavior` | The requested gray hamburger styling belonged to the retired Issues shell, which has been replaced by the shared app shell. |
| #15 | `test` | `tests.test_app_issue_menu.AppIssueMenuTests.test_studio_015_studio_is_a_separate_app` |
| #16 | `test` | `tests.test_app_issue_menu.AppIssueMenuTests.test_studio_016_apps_render_one_issue_action` |
| #18 | `not_behavior` | The old cross-app Coming Up widget was retired when Assistant work moved to Now and app-specific shells. |
| #19 | `test` | `tests.test_app_issue_menu.AppIssueMenuTests.test_studio_019_studio_menu_has_only_its_home_actions` |
| #20 | `test` | `tests.test_design_rules.DesignRuleTests.test_studio_020_apps_do_not_import_each_other` |
| #21 | `test` | `tests.test_scheduler_notes.SchedulerNoteChecklistTests.test_studio_021_make_checklist_uses_only_nested_leaf_bullets` |
| #22 | `not_behavior` | Plan revision belonged to the retired Codex-plan approval pipeline; current Studio decisions use questions and chat follow-ups instead. |
| #23 | `test` | `tests.test_scheduler_notes.SchedulerNoteChecklistTests.test_studio_023_quick_add_appends_plain_list_item` |
| #24 | `not_behavior` | The old Issues progress indicator was removed with that page design and has no current shipped behavior to preserve. |
| #25 | `test` | `tests.test_app_issue_menu.AppIssueMenuTests.test_studio_025_members_and_studio_use_their_own_clean_shells` |
| #26 | `test` | `tests.test_app_issue_menu.AppIssueMenuTests.test_studio_026_studio_launcher_action_is_a_compact_link` |
| #27 | `test` | `tests.test_app_issue_menu.AppIssueMenuTests.test_studio_027_ask_dieter_action_uses_the_shared_header_style` |
| #29 | `not_behavior` | Closed as no longer relevant after the old Issues categories were replaced by one free-form Studio area. |
| #31 | `not_behavior` | Closed as no longer relevant because the retired issue-type system, including demo mode, no longer exists. |
| #32 | `not_behavior` | Closed as superseded by connector-driven project creation; no home-page prompt behavior was shipped. |
| #33 | `not_behavior` | The automated evaluator targeted the retired Codex pipeline and was closed when chat builds and pull requests replaced it. |
| #35 | `test` | `tests.test_assistant.AssistantTests.test_studio_035_reading_and_the_bookstore` |
| #36 | `test` | `tests.test_trainer_strava.WebhookPageTests.test_studio_036_log_page_offers_manual_strava_refresh_and_export` |
| #37 | `test` | `tests.test_thanksgiving_planner.RouteTests.test_studio_037_running_step_timers_can_be_retimed_or_cancelled` |
| #38 | `test` | `tests.test_connector.ConnectorFlowTests.test_studio_038_file_tools_must_be_called_directly` |
| #39 | `test` | `tests.test_connector.ConnectorFlowTests.test_studio_039_tools_added_after_connecting_are_still_reachable` |
| #40 | `test` | `tests.test_media.SaveToolTests.test_studio_040_media_file_tool_has_direct_attachment_schema` |
| #41 | `test` | `tests.test_media.MediaStoreTests.test_studio_041_generated_picture_is_persisted_with_transparency` |
| #42 | `test` | `tests.test_media.MediaPageTests.test_studio_042_chatgpt_sees_media_through_the_connector` |
| #43 | `not_behavior` | Closed without a code change after the proposed private-link workaround was declined. |
| #44 | `test` | `tests.test_mascot.LabTests.test_studio_044_animation_lab_checks_clips_and_bad_joins` |
| #45 | `not_testable` | The promise is that a phone-size pace color key is visually readable at a glance, which CI cannot judge meaningfully from markup alone. Replacement: Open the Trainer heat map at Android phone width and confirm the pace title, labelled ticks, and faster/slower ends remain legible without clipping. |
| #46 | `not_testable` | The promised result is an external Dropbox metadata inventory and depends on private account access not available in CI. Replacement: Run the inventory utility against only the three approved Dropbox paths and confirm every pagination cursor is exhausted and the CSV/JSON summaries are produced. |
| #47 | `test` | `tests.test_trainer_strava.StrideTests.test_studio_047_trainer_can_score_a_planned_workout_before_it_is_run` |
| #48 | `test` | `tests.test_trainer_coach.EnteredWorkoutTests.test_studio_048_athlete_can_keep_their_own_rep_times` |
| #49 | `not_behavior` | The next-day legs prompt was explicitly cancelled before it was built when the fatigue hypothesis was removed. |
| #50 | `test` | `tests.test_capstone.LabelTests.test_studio_050_blind_label_page_shows_no_dieter_numbers` |
| #51 | `test` | `tests.test_capstone.FrozenDetectorTests.test_studio_051_frozen_detector_is_unchanged` |
| #52 | `test` | `tests.test_capstone.FrozenDetectorTests.test_studio_052_capstone_plan_has_only_h1_and_h2` |
| #53 | `test` | `tests.test_memory.MemoryImportTests.test_studio_053_preview_saves_nothing_then_import_sorts_everything` |
| #54 | `test` | `tests.test_memory.MemoryLevelTests.test_studio_054_each_level_reaches_only_where_it_should` |
| #55 | `test` | `tests.test_robin_isolation.RobinIsolationTests.test_studio_055_synthetic_user_memory_is_isolated` |
| #56 | `test` | `tests.test_assistant_board.BoardTests.test_studio_056_panels_show_next_step_and_latest_note` |
| #57 | `test` | `tests.test_memory_flow.MemoryFlowTests.test_studio_057_memory_page_survives_a_part_that_fails` |
| #58 | `test` | `tests.test_trainer_answers.PaceScoringTests.test_studio_058_training_answers_lead_with_a_coach_like_recommendation` |
| #59 | `test` | `tests.test_trainer_answers.PaceScoringTests.test_studio_059_a_named_pace_is_scored_exactly` |
| #61 | `test` | `tests.test_project_builds.ProjectBuildTests.test_studio_061_answer_starts_a_build_and_the_project_says_so` |
| #62 | `test` | `tests.test_connector.ConnectorFlowTests.test_studio_062_claude_gets_the_log_session_tool_and_its_instruction` |
| #63 | `test` | `tests.test_chat_follow_ups.FollowUpTests.test_studio_063_follow_up_continues_the_same_work` |
| #64 | `test` | `tests.test_now_screen.NowTests.test_studio_064_running_builds_show_the_assigned_runner` |
| #65 | `test` | `tests.test_studio.StudioTests.test_studio_065_waiting_without_a_question_returns_to_progress` |
| #66 | `test` | `tests.test_studio.StudioTests.test_studio_066_answer_my_questions_walks_one_at_a_time` |
| #67 | `test` | `tests.test_studio.StudioTests.test_studio_067_priority_and_order` |
| #68 | `not_testable` | The shipped promise is a visual Trainer polish whose value and correctness depend on real-data phone rendering, not a stable machine-checkable behavior. Replacement: Review the Trainer home and week pages in the authenticated phone-size preview, checking the sticky week column and compact stat layout against real runs. |
| #69 | `test` | `tests.test_always_on.AlwaysOnTests.test_studio_069_reports_first_then_projects_with_three_slots` |
| #70 | `test` | `tests.test_repo_tracking.RepoTrackingTests.test_studio_070_lives_in_is_checked_and_defaults_to_dieter` |
| #71 | `test` | `tests.test_project_builds.OtherRepoBuildTests.test_studio_071_dispatch_url_and_workflow` |
| #72 | `test` | `tests.test_codex_lane.CodexLaneTests.test_studio_072_paused_claude_hands_builds_to_codex_one_at_a_time` |
| #73 | `test` | `tests.test_studio.StudioTests.test_studio_073_build_reply_can_close_a_report_or_ask` |
| #74 | `test` | `tests.test_media.MediaPageTests.test_studio_074_upload_several_pictures_at_once` |
| #75 | `test` | `tests.test_assistant.AssistantTests.test_studio_075_old_assistant_addresses_go_to_the_new_pages` |
| #76 | `test` | `tests.test_codex_worker.WorkerTests.test_studio_076_other_repo_build_uses_its_clone_and_dieter_prompt` |
| #77 | `test` | `tests.test_limit_breaker.LimitBreakerTests.test_studio_077_three_fast_failures_hand_work_to_codex` |
| #78 | `not_behavior` | The per-run manual labelling prompt was deliberately removed and superseded by automatic Strava-derived labels in report 96. |
| #79 | `not_behavior` | The manual new-run labelling flow was deliberately removed and superseded by automatic Strava-derived labels in report 96. |
| #80 | `test` | `tests.test_connector.ConnectorFlowTests.test_studio_080_current_tool_list_clears_the_old_list_warning` |
| #81 | `test` | `tests.test_executive_log.ExecutiveLogTests.test_studio_081_pick_then_approval_then_outcome` |
| #82 | `test` | `tests.test_memory_flow.MemoryFlowTests.test_studio_082_external_chat_submits_updates_without_overwriting_memory` |
| #83 | `test` | `tests.test_memory_decisions.MemoryDecisionTests.test_studio_083_records_memory_decisions_and_human_corrections` |
| #84 | `test` | `tests.test_memory_decisions.MemoryDecisionTests.test_studio_084_revision_links_to_the_decision_it_corrects` |
| #85 | `test` | `tests.test_held_merges.HeldMergeTests.test_studio_085_merge_is_available_only_after_tests_pass` |
| #86 | `test` | `tests.test_codex_lane.CodexLaneTests.test_studio_086_start_now_uses_claude_and_background_uses_codex` |
| #87 | `test` | `tests.test_chat_page.ChatPageTests.test_studio_087_chat_is_not_a_studio_tab` |
| #88 | `test` | `tests.test_studio.StudioTests.test_studio_088_finished_reports_do_not_stay_in_progress` |
| #89 | `test` | `tests.test_project_builds.OtherRepoBuildTests.test_studio_089_pull_request_state_asks_the_other_repo` |
| #90 | `test` | `tests.test_now_screen.NowTests.test_studio_090_next_up_is_limited_and_done_today_is_plain` |
| #91 | `not_behavior` | Closed as a duplicate of report 92, whose manual labelling prompt was later superseded by report 96. |
| #92 | `not_behavior` | The capstone manual-labelling prompt was deliberately superseded by automatic Strava-derived labels in report 96. |
| #93 | `test` | `tests.test_project_builds.ReplyTests.test_studio_093_reply_handoff_puts_action_in_for_you` |
| #94 | `test` | `tests.test_studio.StudioTests.test_studio_094_now_navigation_and_retired_route` |
| #95 | `test` | `tests.test_assistant.AssistantTests.test_studio_095_todo_link_opens_work_and_drives_notifications` |
| #96 | `test` | `tests.test_capstone.LabelTests.test_studio_096_new_runs_do_not_create_labelling_chore_or_push`<br>`tests.test_capstone.LabelTests.test_capstone_project_shows_automatic_strava_label_breakdown` |
| #97 | `test` | `tests.test_assistant_calendar.AssistantCalendarTests.test_studio_097_sync_creates_updates_and_deletes_only_tagged_event` |
| #99 | `test` | `tests.test_assistant.AssistantTests.test_studio_099_completing_and_reopening_todo_updates_its_notification` |
| #100 | `test` | `tests.test_assistant.AssistantTests.test_studio_100_todo_tool_uses_arizona_date_after_utc_midnight` |
| #101 | `test` | `tests.test_notify_push.PushPageTests.test_studio_101_notification_click_recovers_from_focus_rejection` |
| #102 | `test` | `tests.test_notify_push.PushTests.test_studio_102_post_sends_push_inside_the_request`<br>`tests.test_notify_push.PushTests.test_studio_102_webpush_marks_interrupting_notifications_urgent` |
| #103 | `test` | `tests.test_studio.StartNowTests.test_studio_103_codex_reply_refreshes_heartbeat_before_picker` |
| #104 | `test` | `tests.test_usage_monitor.UsageMonitorTests.test_studio_104_posts_skipped_thresholds_once_per_window` |
| #105 | `test` | `tests.test_assistant.AssistantTests.test_studio_105_usage_page_groups_providers_and_accepts_claude_readings`<br>`tests.test_usage_monitor.UsageMonitorTests.test_studio_105_keeps_products_and_api_spending_separate` |
| #106 | `test` | `tests.test_notify_push.PushPageTests.test_studio_106_notification_click_resolves_urls_on_the_origin` |
| #107 | `test` | `tests.test_trainer_coros.CorosTests.test_studio_107_new_watch_runs_come_from_coros_into_the_log` |
| #108 | `test` | `tests.test_runner_handoff.RunnerHandoffTests.test_studio_108_connector_work_waits_for_a_capable_runner` |
| #109 | `test` | `tests.test_studio.StudioTests.test_studio_109_last_answer_goes_to_the_next_for_you_item` |
| #110 | `test` | `tests.test_codex_lane.CodexLaneTests.test_studio_110_claude_waits_when_weekly_usage_is_ahead` |
| #111 | `test` | `tests.test_build_claims.GateTests.test_studio_111_overlapping_build_pauses_and_resumes` |
| #112 | `test` | `tests.test_refresh_claude_usage.ClaudeUsageRefreshTests.test_studio_112_fresh_reading_skips_claude`<br>`tests.test_refresh_claude_usage.ClaudeUsageRefreshTests.test_studio_112_stale_reading_runs_smallest_claude_session_with_scoped_token` |
| #113 | `test` | `tests.test_regressions.RegressionTests.test_studio_113_words_that_mean_it_used_to_work` |
| #114 | `test` | `tests.test_studio.StartNowTests.test_studio_114_held_pull_request_closes_after_merge` |
| #115 | `test` | `tests.test_build_stop_redirect.RouteTests.test_studio_115_build_chat_has_no_ask_dieter_control` |
| #116 | `test` | `tests.test_studio_116_meal_planning.Studio116MealPlanningTests.test_studio_116_suggestions_avoid_recent_disliked_and_repetitive_proteins`<br>`tests.test_studio_116_meal_planning.Studio116MealPlanningTests.test_studio_116_proposal_is_saved_per_person_and_week`<br>`tests.test_studio_116_meal_planning.Studio116MealPlanningTests.test_studio_116_notification_window_is_saturday_morning`<br>`tests.test_shopping_lists.ShoppingRouteTests.test_studio_116_have_it_is_remembered_for_future_lists_and_can_be_undone`<br>`tests.test_connector.ConnectorFlowTests.test_studio_116_week_list_is_plain_and_omits_checked_and_pantry_items` |
| #117 | `test` | `tests.test_studio.StudioTests.test_studio_117_every_completion_path_requires_a_deployed_disposition` |
| #118 | `test` | `tests.test_always_on.AlwaysOnTests.test_studio_118_nothing_to_build_reply_is_not_restarted` |
| #119 | `test` | `tests.test_runner_handoff.RunnerHandoffTests.test_studio_119_real_codex_result_closes_the_build_row`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_119_codex_work_preserves_worker_identity`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_119_stale_duet_lane_falls_back_to_eligible_codex_worker`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_119_fresh_duet_lane_is_not_taken_by_codex` |
| #120 | `test` | `tests.test_trainer_coros.CorosTests.test_studio_120_strava_is_stored_when_coros_has_nothing_yet` |
| #121 | `test` | `tests.test_codex_worker.WorkerTests.test_studio_121_codex_is_found_on_path_or_in_the_desktop_app` |
| #122 | `test` | `tests.test_design_rules.DesignRuleTests.test_studio_122_computers_use_the_top_dock_at_narrow_widths` |
| #124 | `test` | `tests.test_trainer_injuries.InjuryEvidenceTests.test_studio_124_connector_requires_history_first_and_non_causal_wording`<br>`tests.test_trainer_plan.PageTests.test_studio_124_private_injury_timeline_groups_and_corrects_evidence` |
| #125 | `test` | `tests.test_trainer_injuries.InjuryEvidenceTests.test_studio_125_after_run_reflection_reaches_injury_history_once`<br>`tests.test_trainer_recovery.RecoveryTests.test_studio_125_existing_reflection_suppresses_recovery_prompt` |
| #126 | `test` | `tests.test_health_checks.HealthCheckTests.test_studio_126_hourly_runner_leases_skips_and_does_not_replay` |
| #127 | `test` | `tests.test_now_screen.TimelineTests.test_studio_127_timeline_uses_achievement_and_keeps_running_bars_open` |
| #128 | `test` | `tests.test_always_on.AlwaysOnTests.test_studio_128_wrong_repo_reply_is_an_empty_run` |
| #129 | `test` | `tests.test_runner_handoff.RunnerHandoffTests.test_studio_129_terminal_callback_without_reply_closes_the_build` |
| #130 | `test` | `tests.test_studio.StartNowTests.test_studio_130_first_build_gets_open_reports_and_duplicate_is_folded` |
| #131 | `test` | `tests.test_always_on.AlwaysOnTests.test_studio_131_warns_after_two_idle_hours_with_skip_reasons`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_131_a_new_note_or_reopen_wakes_an_empty_report`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_131_stale_stop_and_ready_next_phase_stay_eligible`<br>`tests.test_studio.StudioTests.test_studio_131_watching_reports_do_not_block_reports_after_them` |
| #133 | `test` | `tests.test_health_checks.HealthCheckTests.test_studio_133_diagnostic_reuses_one_incident_then_recovers` |
| #134 | `test` | `tests.test_notify_push.PushPageTests.test_studio_134_notification_click_times_out_stalled_focus` |
| #135 | `test` | `tests.test_notify_push.PushPageTests.test_studio_135_recovered_health_incident_keeps_click_fallback` |
| #136 | `test` | `tests.test_usage_monitor.UsageMonitorTests.test_studio_136_build_tokens_are_attributed_and_retries_replace_cumulative_values` |
| #137 | `test` | `tests.test_health_checks.HealthCheckTests.test_studio_137_service_worker_probe_does_not_make_a_self_request` |
| #138 | `test` | `tests.test_runner_handoff.RunnerHandoffTests.test_studio_138_build_notes_do_not_wake_an_empty_project`<br>`tests.test_project_builds.ProjectBuildTests.test_studio_138_picker_skips_dated_and_human_only_actions`<br>`tests.test_health_checks.HealthCheckTests.test_studio_138_restart_loop_names_empty_project_runs` |
| #139 | `test` | `tests.test_studio_intake.StudioIntakeTests.test_studio_139_duplicate_requires_explicit_merge_or_reasoned_override`<br>`tests.test_studio_intake.StudioIntakeTests.test_studio_139_sensitive_work_creates_pending_curtis_questions`<br>`tests.test_studio_139.DeferredNoteTests.test_studio_139_starting_and_working_notes_do_not_change_status_or_restart`<br>`tests.test_studio_139.DeferredNoteTests.test_studio_139_stopped_build_notes_reach_the_next_build_once_in_order`<br>`tests.test_studio_139.ApprovalGateTests.test_studio_139_pending_approval_blocks_cloud_start_and_picker`<br>`tests.test_studio_139.ApprovalGateTests.test_studio_139_pending_approval_blocks_laptop_worker_claim`<br>`tests.test_codex_lane.CodexLaneTests.test_studio_139_report_pc_work_goes_to_a_pc_worker`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_139_two_plan_phases_complete_in_one_build`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_139_phase_progress_survives_a_stopped_build`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_139_rejects_unknown_or_out_of_order_phase`<br>`tests.test_build_prompt.BuildPromptTests.test_studio_139_structured_phases_continue_in_one_run` |
| #140 | `test` | `tests.test_project_builds.ProjectBuildTests.test_studio_140_explicit_eligibility_and_selected_action_reach_worker` |
| #141 | `not_behavior` | A re-read of the Strava terms recorded in the capstone documents; no Dieter behavior changed. |
| #142 | `test` | `tests.test_studio_142_multi_user_readiness.Studio142MultiUserReadinessTests.test_studio_142_sessions_resolve_only_the_exact_active_account`<br>`tests.test_studio_142_multi_user_readiness.Studio142MultiUserReadinessTests.test_studio_142_project_sharing_and_revocation_are_owner_scoped`<br>`tests.test_studio_142_multi_user_readiness.Studio142MultiUserReadinessTests.test_studio_142_recipe_ids_require_owner_or_explicit_edit_share`<br>`tests.test_studio_142_multi_user_readiness.Studio142MultiUserReadinessTests.test_studio_142_trainer_activity_and_session_ids_follow_grants` |
| #143 | `test` | `tests.test_studio_143_pilot.Studio143PilotGateTests.test_studio_143_synthetic_coros_and_strava_pilot_gate` |
| #144 | `test` | `tests.test_studio_144_personal_cookbooks.Studio144PersonalCookbooksTests.test_studio_144_synthetic_two_cook_permission_and_compatibility_gate` |
| #145 | `test` | `tests.test_studio_145_shared_evals.Studio145SharedEvaluationTests.test_studio_145_shared_harness_scores_all_dimensions_and_app_pilots` |
| #147 | `test` | `tests.test_now_screen.ProjectedWorkTests.test_studio_147_separates_ready_running_blocked_and_unknown_estimates`<br>`tests.test_now_screen.TimelineTests.test_studio_147_duration_estimate_uses_completed_history` |
| #148 | `test` | `tests.test_studio.StartNowTests.test_studio_148_merge_preserves_dependencies_atomically_and_is_retry_safe` |
| #149 | `test` | `tests.test_runner_handoff.RunnerHandoffTests.test_studio_149_capabilities_stay_with_each_worker_regardless_of_checkin_order`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_149_heartbeat_refreshes_only_the_worker_that_owns_the_build`<br>`tests.test_runner_handoff.RunnerHandoffTests.test_studio_149_offline_owner_does_not_stop_another_workers_build`<br>`tests.test_codex_worker.WorkerTests.test_studio_149_build_callbacks_identify_the_worker` |
| #150 | `test` | `tests.test_public_repo.PublicRepoTests.test_studio_150_tracked_files_hold_no_private_results`<br>`tests.test_public_repo.PublicRepoTests.test_studio_150_synthetic_private_results_are_caught`<br>`tests.test_public_repo.PublicRepoTests.test_studio_150_hook_stops_the_commit` |
| #151 | `test` | `tests.test_studio_151.MultilaneSchedulerTests.test_studio_151_one_preference_routes_start_now_and_background_to_codex`<br>`tests.test_studio_151.MultilaneSchedulerTests.test_studio_151_independent_claude_and_codex_jobs_run_together`<br>`tests.test_studio_151.MultilaneSchedulerTests.test_studio_151_workers_skip_ineligible_head_and_each_own_one_lane`<br>`tests.test_studio_151.MultilaneSchedulerTests.test_studio_151_same_file_conflict_serializes_but_priority_is_not_a_dependency` |
| #152 | `not_behavior` | A harmless live-check artifact created while verifying report 139's duplicate matcher; it promised no independent behavior and report 139's automated tests cover the matcher. |
| #153 | `test` | `tests.test_studio_153_owned_history.Studio153OwnedHistoryTests.test_studio_153_source_identity_is_idempotent_and_keeps_provenance`<br>`tests.test_studio_153_owned_history.Studio153OwnedHistoryTests.test_matching_is_deterministic_and_isolated_by_athlete`<br>`tests.test_studio_153_owned_history.Studio153OwnedHistoryTests.test_ambiguous_or_out_of_tolerance_runs_stay_unmatched`<br>`tests.test_studio_153_coros_history.Studio153CorosHistoryTests.test_studio_153_walks_complete_coros_history_and_repairs_dates`<br>`tests.test_studio_153_coros_history.Studio153CorosLocalTimeTests.test_studio_153_an_unbelievable_fit_offset_is_ignored`<br>`tests.test_studio_153_coros_history.Studio153CorosLocalTimeTests.test_studio_153_a_ride_saved_on_1989_is_put_back_and_replaces_stravas_copy`<br>`tests.test_studio_153_zepp_import.Studio153ZeppImportTests.test_studio_153_zepp_import_is_repeatable_scoped_and_aggregates_heart_rate`<br>`tests.test_studio_153_zepp_import.Studio153ZeppImportTests.test_studio_153_zepp_zip_is_layout_independent_and_rejects_unsafe_archives`<br>`tests.test_studio_153_zepp_import.Studio153ZeppImportTests.test_studio_153_zepp_malformed_rows_are_counted_without_raw_contents`<br>`tests.test_studio_153_coverage.Studio153CoverageTests.test_studio_153_monthly_coverage_counts_matches_and_boundaries`<br>`tests.test_studio_153_coverage.Studio153CoverageTests.test_studio_153_coverage_indexes_log_without_changing_strava_rows_or_other_athletes` |
| #154 | `test` | `tests.test_studio_154.UnifiedReservationTests.test_studio_154_exhausted_codex_falls_back_to_eligible_claude`<br>`tests.test_studio_154.UnifiedReservationTests.test_studio_154_exhausted_claude_falls_back_to_eligible_codex`<br>`tests.test_studio_154.UnifiedReservationTests.test_studio_154_simultaneous_checkins_reserve_a_job_at_most_once`<br>`tests.test_studio_154.UnifiedReservationTests.test_studio_154_reservation_rechecks_claim_approval_and_capability_gates` |
| #155 | `test` | `tests.test_usage_monitor.UsageMonitorTests.test_studio_155_expired_allowance_windows_are_stale`<br>`tests.test_usage_monitor.UsageMonitorTests.test_studio_155_current_windows_show_pacing_and_worker_samples_are_deduplicated`<br>`tests.test_assistant.AssistantTests.test_studio_155_usage_page_has_one_card_per_provider_and_explicit_missing_state`<br>`tests.test_assistant.AssistantTests.test_studio_155_usage_view_formats_reset_countdown_and_pacing` |
| #156 | `test` | `tests.test_studio_156.Studio156Tests.test_studio_156_connector_answer_is_attributed_and_cannot_approve`<br>`tests.test_studio_156.Studio156Tests.test_studio_156_only_exact_approve_option_approves`<br>`tests.test_studio_156.Studio156Tests.test_studio_156_merged_sensitive_request_creates_gate`<br>`tests.test_studio_156.Studio156Tests.test_studio_156_stopped_callback_cannot_advance_phase` |
| #157 | `test` | `tests.test_studio_157_trainer_baseline.Studio157TrainerBaselineTests.test_studio_157_mixed_week_counts_only_runs_and_bounds_the_snapshot`<br>`tests.test_studio_157_trainer_baseline.Studio157TrainerBaselineTests.test_studio_157_rides_only_never_become_running_plan_inputs`<br>`tests.test_studio_157_trainer_baseline.Studio157TrainerBaselineTests.test_studio_157_missing_heart_rate_labels_the_zone_fallback`<br>`tests.test_trainer_coros.NewRunnerHistoryTests.test_studio_157_backfill_refreshes_once_after_an_out_of_order_batch` |
| #158 | `test` | `tests.test_usage_monitor.UsageMonitorTests.test_studio_158_duet_credit_spend_stays_separate_from_claude_plan`<br>`tests.test_assistant.AssistantTests.test_studio_158_duet_reports_credit_through_connector_and_gets_its_own_card` |
| #159 | `test` | `tests.test_studio_159.DuetLaneReservationTests.test_studio_159_claude_and_codex_skip_duet_reserved_report`<br>`tests.test_studio_159.DuetLaneReservationTests.test_studio_159_duet_claim_is_single_winner_and_renewable`<br>`tests.test_studio_159.DuetLaneReservationTests.test_studio_159_duet_claim_obeys_approval_and_file_claim_gates`<br>`tests.test_studio_159.DuetLaneReservationTests.test_studio_159_expired_lease_recovers_but_reassignment_removes_it`<br>`tests.test_studio_159.DuetLaneReservationTests.test_studio_159_completion_retry_is_idempotent`<br>`tests.test_studio_159.DuetLaneReservationTests.test_studio_159_builder_label_and_lease_are_visible`<br>`tests.test_studio_159.DuetLaneReservationTests.test_studio_159_duet_routine_keeps_safety_workflows_on_hold` |
| #160 | `test` | `tests.test_studio_160.Studio160ReflectionTests.test_studio_160_mixed_source_day_saves_only_the_chosen_personal_reflection`<br>`tests.test_studio_160.Studio160ReflectionTests.test_studio_160_coros_only_reflection_and_ai_policy_still_work`<br>`tests.test_studio_160.Studio160ReflectionTests.test_studio_160_strava_only_accepts_words_without_returning_activity_fields`<br>`tests.test_studio_160.Studio160ReflectionTests.test_studio_160_existing_reflection_is_edited_and_recovery_words_remain_available` |
| #161 | `test` | `tests.test_studio_161.Studio161DuetIsolationTests.test_studio_161_distinct_workers_claim_distinct_jobs_and_retry_their_own`<br>`tests.test_studio_161.Studio161DuetIsolationTests.test_studio_161_renewal_and_completion_are_fenced_to_worker_and_attempt`<br>`tests.test_studio_161.Studio161DuetIsolationTests.test_studio_161_queued_reassignment_updates_report_and_attempt_together` |
| #162 | `test` | `tests.test_health_checks.HealthCheckTests.test_studio_162_restart_loop_does_not_count_queued_reservations` |
| #163 | `test` | `tests.test_studio_163.Studio163AutomaticDuetTests.test_studio_163_current_credit_assigns_one_duet_job_and_keeps_claude_running`<br>`tests.test_studio_163.Studio163AutomaticDuetTests.test_studio_163_missing_stale_or_unavailable_credit_never_assigns_duet`<br>`tests.test_studio_163.Studio163AutomaticDuetTests.test_studio_163_area_and_file_claim_guards_still_serialize_duet`<br>`tests.test_studio_163.Studio163AutomaticDuetTests.test_studio_163_stale_and_unavailable_duet_attempts_fall_back_atomically` |
| #165 | `test` | `tests.test_studio_165_memory_retrieval.Studio165MemoryRetrievalTests.test_studio_165_repeatable_scores_cover_retrieval_stale_facts_corrections_and_noise`<br>`tests.test_studio_165_memory_retrieval.Studio165MemoryRetrievalTests.test_studio_165_stale_or_irrelevant_answers_lower_the_named_scores` |
| #167 | `test` | `tests.test_studio_167.Studio167IntakeTests.test_studio_167_replayed_batch_accepts_distinct_requests_sharing_boilerplate`<br>`tests.test_studio_167.Studio167IntakeTests.test_studio_167_genuine_duplicates_are_still_caught`<br>`tests.test_studio_167.Studio167IntakeTests.test_studio_167_shared_constraints_alone_never_match`<br>`tests.test_studio_167.Studio167IntakeTests.test_studio_167_same_area_is_not_a_dependency`<br>`tests.test_studio_167.Studio167DuetReachTests.test_studio_167_filed_request_beside_unfinished_area_work_reaches_duet` |
| #169 | `test` | `tests.test_studio_169.Studio169DuetReservationTests.test_studio_169_deadline_tracks_next_utc_wake_with_five_minute_grace`<br>`tests.test_studio_169.Studio169DuetReservationTests.test_studio_169_duet_reservation_does_not_make_codex_busy`<br>`tests.test_studio_169.Studio169DuetReservationTests.test_studio_169_deadline_and_short_credit_fall_back_atomically` |
| #170 | `test` | `tests.test_invitations.NamedInvitationTests.test_token_is_hashed_bound_to_email_and_single_use`<br>`tests.test_invitations.NamedInvitationTests.test_expiry_and_revocation_stop_acceptance`<br>`tests.test_studio_170_kitchen_pilot.Studio170KitchenPilotTests.test_studio_170_kitchen_member_has_empty_cookbook_and_only_kitchen_navigation`<br>`tests.test_studio_170_kitchen_pilot.Studio170KitchenPilotTests.test_studio_170_kitchen_deactivation_revokes_shares_sessions_and_connector`<br>`tests.test_studio_170_trainer_pilot.Studio170TrainerPilotTests.test_studio_170_named_trainer_invite_starts_existing_consent_flow`<br>`tests.test_studio_170_trainer_pilot.Studio170TrainerPilotTests.test_studio_170_trainer_removal_disconnects_providers_coaches_and_sessions`<br>`tests.test_studio_170_pilot_gate.Studio170PilotGateTests.test_studio_170_private_launch_checklist_is_owner_only_and_persistent` |
| #171 | `test` | `tests.test_studio_171.Studio171PerWorkoutPolicyTests.test_studio_171_account_with_strava_keeps_allowed_ai_rows_working`<br>`tests.test_studio_171.Studio171PerWorkoutPolicyTests.test_studio_171_strava_only_is_quietly_empty_not_account_refusal`<br>`tests.test_studio_171.Studio171PerWorkoutPolicyTests.test_studio_171_owned_files_are_allowed_and_unknown_sources_fail_closed` |
| #172 | `test` | `tests.test_studio_172.Studio172LiveLeaseTests.test_studio_172_live_lease_survives_unknown_credit`<br>`tests.test_studio_172.Studio172LiveLeaseTests.test_studio_172_expired_lease_still_comes_back`<br>`tests.test_studio_172.Studio172LiveLeaseTests.test_studio_172_unknown_credit_refuses_new_claims_but_returns_held_lease` |
| #176 | `test` | `tests.test_studio_176.Studio176BlockedReportTests.test_studio_176_detects_blocked_replies`<br>`tests.test_studio_176.Studio176BlockedReportTests.test_studio_176_blocked_reply_records_the_prerequisite`<br>`tests.test_studio_176.Studio176BlockedReportTests.test_studio_176_existing_after_is_kept_and_unknown_reports_ignored`<br>`tests.test_studio_176.Studio176BlockedReportTests.test_studio_176_replay_starts_the_blocked_report_once`<br>`tests.test_studio_176.Studio176BlockedReportTests.test_studio_176_eligible_again_once_the_blocker_is_done_or_after_an_hour`<br>`tests.test_studio_176.Studio176BlockedReportTests.test_studio_176_an_older_running_build_keeps_the_report_out` |
