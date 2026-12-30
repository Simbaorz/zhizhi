-- Upgrade DDL for existing Zhizhi / Gewu Agent Runtime MySQL 8.0+ databases.
-- Run this script BEFORE starting upgraded application processes on an existing database.
-- Fresh databases create all tables and columns via SQLAlchemy metadata.create_all().
-- Uses INFORMATION_SCHEMA checks inside a temporary stored procedure so it is strictly
-- MySQL 8.0 compatible and safe to re-run idempotently.

DELIMITER $$

DROP PROCEDURE IF EXISTS zhizhi_upgrade_20261230$$

CREATE PROCEDURE zhizhi_upgrade_20261230()
BEGIN
    DECLARE v_schema VARCHAR(64);
    SET v_schema = DATABASE();

    -- 1. agent_conversation: add subagent hierarchy and denormalized query columns
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND column_name = 'conversation_type'
    ) THEN
        ALTER TABLE agent_conversation
            ADD COLUMN conversation_type VARCHAR(16) NOT NULL DEFAULT 'main' AFTER title;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND column_name = 'parent_conversation_id'
    ) THEN
        ALTER TABLE agent_conversation
            ADD COLUMN parent_conversation_id VARCHAR(64) NULL AFTER conversation_type;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND column_name = 'outer_conversation_id'
    ) THEN
        ALTER TABLE agent_conversation
            ADD COLUMN outer_conversation_id VARCHAR(255) NOT NULL DEFAULT '' AFTER updated_at;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND column_name = 'owner_display_name'
    ) THEN
        ALTER TABLE agent_conversation
            ADD COLUMN owner_display_name VARCHAR(128) NOT NULL DEFAULT '' AFTER outer_conversation_id;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND column_name = 'actor_role'
    ) THEN
        ALTER TABLE agent_conversation
            ADD COLUMN actor_role VARCHAR(32) NOT NULL DEFAULT '' AFTER owner_display_name;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND column_name = 'agent_key'
    ) THEN
        ALTER TABLE agent_conversation
            ADD COLUMN agent_key VARCHAR(64) NOT NULL DEFAULT '' AFTER actor_role;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND column_name = 'org_level_1'
    ) THEN
        ALTER TABLE agent_conversation
            ADD COLUMN org_level_1 VARCHAR(64) NOT NULL DEFAULT '' AFTER agent_key;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND column_name = 'org_level_2'
    ) THEN
        ALTER TABLE agent_conversation
            ADD COLUMN org_level_2 VARCHAR(64) NOT NULL DEFAULT '' AFTER org_level_1;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND column_name = 'org_level_3'
    ) THEN
        ALTER TABLE agent_conversation
            ADD COLUMN org_level_3 VARCHAR(64) NOT NULL DEFAULT '' AFTER org_level_2;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND constraint_name = 'fk_agent_conversation_parent'
    ) THEN
        ALTER TABLE agent_conversation
            ADD CONSTRAINT fk_agent_conversation_parent
                FOREIGN KEY (parent_conversation_id) REFERENCES agent_conversation (id) ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.statistics
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND index_name = 'idx_agent_conversation_parent'
    ) THEN
        CREATE INDEX idx_agent_conversation_parent ON agent_conversation (parent_conversation_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.statistics
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND index_name = 'idx_agent_conversation_outer'
    ) THEN
        CREATE INDEX idx_agent_conversation_outer ON agent_conversation (outer_conversation_id);
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.statistics
        WHERE table_schema = v_schema AND table_name = 'agent_conversation'
          AND index_name = 'idx_agent_conversation_owner' AND column_name = 'subscriber_id'
    ) THEN
        DROP INDEX idx_agent_conversation_owner ON agent_conversation;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.statistics
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND index_name = 'idx_agent_conversation_owner'
    ) THEN
        CREATE INDEX idx_agent_conversation_owner ON agent_conversation (owner_principal_id, updated_at);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.statistics
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND index_name = 'idx_agent_conversation_org_level_2'
    ) THEN
        CREATE INDEX idx_agent_conversation_org_level_2 ON agent_conversation (org_level_2, updated_at);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.statistics
        WHERE table_schema = v_schema AND table_name = 'agent_conversation' AND index_name = 'idx_agent_conversation_updated'
    ) THEN
        CREATE INDEX idx_agent_conversation_updated ON agent_conversation (updated_at);
    END IF;

    -- 2. agent_run: add subagent lineage columns, FKs, unique constraint, and index
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_run' AND column_name = 'parent_run_id'
    ) THEN
        ALTER TABLE agent_run
            ADD COLUMN parent_run_id VARCHAR(64) NULL AFTER id;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'agent_run' AND column_name = 'parent_tool_message_id'
    ) THEN
        ALTER TABLE agent_run
            ADD COLUMN parent_tool_message_id VARCHAR(64) NULL AFTER parent_run_id;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_schema = v_schema AND table_name = 'agent_run' AND constraint_name = 'fk_agent_run_parent'
    ) THEN
        ALTER TABLE agent_run
            ADD CONSTRAINT fk_agent_run_parent
                FOREIGN KEY (parent_run_id) REFERENCES agent_run (id) ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_schema = v_schema AND table_name = 'agent_run' AND constraint_name = 'fk_agent_run_parent_tool_message'
    ) THEN
        ALTER TABLE agent_run
            ADD CONSTRAINT fk_agent_run_parent_tool_message
                FOREIGN KEY (parent_tool_message_id) REFERENCES agent_conversation_message (id) ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_schema = v_schema AND table_name = 'agent_run' AND constraint_name = 'uk_agent_run_parent_tool'
    ) THEN
        ALTER TABLE agent_run
            ADD CONSTRAINT uk_agent_run_parent_tool UNIQUE (parent_tool_message_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.statistics
        WHERE table_schema = v_schema AND table_name = 'agent_run' AND index_name = 'idx_agent_run_parent'
    ) THEN
        CREATE INDEX idx_agent_run_parent ON agent_run (parent_run_id, created_at);
    END IF;

    -- 3. Pre-release platform table adjustments (if tables already exist)
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = v_schema AND table_name = 'zhizhi_prompt_fragment_group'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'zhizhi_prompt_fragment_group' AND column_name = 'parent_key'
    ) THEN
        ALTER TABLE zhizhi_prompt_fragment_group
            ADD COLUMN parent_key VARCHAR(64) NOT NULL DEFAULT '' AFTER parent_id;
        UPDATE zhizhi_prompt_fragment_group SET parent_key = COALESCE(parent_id, '');
        IF EXISTS (
            SELECT 1 FROM information_schema.statistics
            WHERE table_schema = v_schema AND table_name = 'zhizhi_prompt_fragment_group'
              AND index_name = 'uk_zhizhi_prompt_group_parent_name'
        ) THEN
            ALTER TABLE zhizhi_prompt_fragment_group
                DROP INDEX uk_zhizhi_prompt_group_parent_name;
        END IF;
        ALTER TABLE zhizhi_prompt_fragment_group
            ADD CONSTRAINT uk_zhizhi_prompt_group_parent_name UNIQUE (parent_key, name);
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = v_schema AND table_name = 'zhizhi_runtime_instance_snapshot'
          AND column_name = 'rss_bytes' AND data_type = 'int'
    ) THEN
        ALTER TABLE zhizhi_runtime_instance_snapshot
            MODIFY COLUMN rss_bytes BIGINT NOT NULL DEFAULT 0;
    END IF;
END$$

CALL zhizhi_upgrade_20261230()$$
DROP PROCEDURE zhizhi_upgrade_20261230$$

DELIMITER ;
