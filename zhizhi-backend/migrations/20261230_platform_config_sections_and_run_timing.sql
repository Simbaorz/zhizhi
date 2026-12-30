-- Upgrade DDL for existing Zhizhi / Gewu Agent Runtime MySQL 8.0+ databases.
-- Execution order & scope:
--   Run this migration BEFORE deploying the new application binaries.
--   Orthogonal to `20261230_upgrade_agent_runtime_and_platform.sql` (safe in either order).
-- Covers:
--   1. Converting `zhizhi_platform_config` from legacy single-row columns (`id='global'`)
--      to section-based JSON rows, migrating existing `sync_scheduler` and
--      `conversation_runtime` values while leaving newly introduced sections absent
--      (`version=0`) so existing YAML/Apollo settings remain active until saved in Admin UI.
--   2. Adding per-run execution timing columns (`duration_ms`, `timing_summary`) to `agent_run`.
-- Strictly MySQL 8.0 compatible and safe to re-run idempotently.

SET NAMES utf8mb4;

DELIMITER $$

DROP PROCEDURE IF EXISTS zhizhi_upgrade_kernel_20261230$$

CREATE PROCEDURE zhizhi_upgrade_kernel_20261230()
BEGIN
    DECLARE v_schema VARCHAR(64);
    DECLARE v_has_config_table INT DEFAULT 0;
    DECLARE v_has_section_col INT DEFAULT 0;
    DECLARE v_has_snapshot_col INT DEFAULT 0;

    SET v_schema = DATABASE();
    IF v_schema IS NULL OR v_schema = '' THEN
        SIGNAL SQLSTATE '45000'
            SET MESSAGE_TEXT = 'No default database selected. Execute USE <database> before running this migration.';
    END IF;

    -- 1. Upgrade zhizhi_platform_config to section-based JSON rows
    SELECT COUNT(*)
      INTO v_has_config_table
      FROM information_schema.tables
     WHERE table_schema = v_schema
       AND table_name = 'zhizhi_platform_config';

    IF v_has_config_table > 0 THEN
        SELECT COUNT(*)
          INTO v_has_section_col
          FROM information_schema.columns
         WHERE table_schema = v_schema
           AND table_name = 'zhizhi_platform_config'
           AND column_name = 'section';

        IF v_has_section_col = 0 THEN
            SELECT COUNT(*)
              INTO v_has_snapshot_col
              FROM information_schema.columns
             WHERE table_schema = v_schema
               AND table_name = 'zhizhi_platform_config'
               AND column_name = 'agent_snapshot_refresh_interval_seconds';

            DROP TABLE IF EXISTS zhizhi_platform_config_v2;
            DROP TABLE IF EXISTS zhizhi_platform_config_legacy_backup;

            CREATE TABLE zhizhi_platform_config_v2 (
                section VARCHAR(64) NOT NULL,
                config JSON NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                updated_by_admin_user_id VARCHAR(64) NOT NULL DEFAULT '',
                update_time DATETIME NOT NULL,
                PRIMARY KEY (section)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

            INSERT INTO zhizhi_platform_config_v2 (section, config, version, updated_by_admin_user_id, update_time)
            SELECT
                'sync_scheduler',
                JSON_OBJECT(
                    'mcp_scan_interval_seconds', COALESCE(mcp_scan_interval_seconds, 60),
                    'mcp_max_concurrency', COALESCE(mcp_max_concurrency, 4)
                ),
                GREATEST(COALESCE(version, 1), 1),
                COALESCE(updated_by_admin_user_id, 'system'),
                COALESCE(update_time, UTC_TIMESTAMP())
            FROM zhizhi_platform_config
            WHERE id = 'global';

            IF v_has_snapshot_col > 0 THEN
                SET @sql_conv = '
                    INSERT INTO zhizhi_platform_config_v2 (section, config, version, updated_by_admin_user_id, update_time)
                    SELECT
                        ''conversation_runtime'',
                        JSON_OBJECT(
                            ''snapshot_refresh_interval_seconds'', COALESCE(agent_snapshot_refresh_interval_seconds, 300)
                        ),
                        1,
                        COALESCE(updated_by_admin_user_id, ''system''),
                        COALESCE(update_time, UTC_TIMESTAMP())
                    FROM zhizhi_platform_config
                    WHERE id = ''global''
                ';
                PREPARE stmt_conv FROM @sql_conv;
                EXECUTE stmt_conv;
                DEALLOCATE PREPARE stmt_conv;
                SET @sql_conv = NULL;
            END IF;

            RENAME TABLE zhizhi_platform_config TO zhizhi_platform_config_legacy_backup,
                         zhizhi_platform_config_v2 TO zhizhi_platform_config;
        END IF;

        -- Self-healing cleanup even if a previous run disconnected after RENAME TABLE
        DROP TABLE IF EXISTS zhizhi_platform_config_v2;
        DROP TABLE IF EXISTS zhizhi_platform_config_legacy_backup;
    END IF;

    -- 2. agent_run: add duration_ms and timing_summary columns
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = v_schema AND table_name = 'agent_run'
    ) THEN
        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = v_schema AND table_name = 'agent_run' AND column_name = 'duration_ms'
        ) THEN
            ALTER TABLE agent_run ADD COLUMN duration_ms BIGINT NULL;
        END IF;

        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = v_schema AND table_name = 'agent_run' AND column_name = 'timing_summary'
        ) THEN
            ALTER TABLE agent_run ADD COLUMN timing_summary JSON NULL;
        END IF;
    END IF;
END$$

DELIMITER ;

CALL zhizhi_upgrade_kernel_20261230();
DROP PROCEDURE IF EXISTS zhizhi_upgrade_kernel_20261230;
