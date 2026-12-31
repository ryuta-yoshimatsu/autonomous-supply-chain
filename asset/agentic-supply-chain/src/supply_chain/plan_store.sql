-- Tables and the approval function of the plan store. `{schema}` is replaced by the schema name; safe to run again.
CREATE SCHEMA IF NOT EXISTS {schema};

CREATE TABLE IF NOT EXISTS {schema}.plan_status (
  status       text PRIMARY KEY,
  ordinal      int NOT NULL,
  is_terminal  boolean NOT NULL DEFAULT false,
  description  text
);

CREATE TABLE IF NOT EXISTS {schema}.allowed_transition (
  from_status     text NOT NULL REFERENCES {schema}.plan_status,
  to_status       text NOT NULL REFERENCES {schema}.plan_status,
  action          text NOT NULL,
  requires_human  boolean NOT NULL DEFAULT false,
  PRIMARY KEY (from_status, to_status)
);

CREATE TABLE IF NOT EXISTS {schema}.scenario (
  scenario_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name         text NOT NULL UNIQUE,
  description  text,
  assumptions  jsonb NOT NULL DEFAULT '{}'::jsonb,
  is_baseline  boolean NOT NULL DEFAULT false,
  created_by   text NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS scenario_one_baseline ON {schema}.scenario (is_baseline) WHERE is_baseline;

CREATE TABLE IF NOT EXISTS {schema}.plan_version (
  plan_version_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  plan_type          text NOT NULL CHECK (plan_type IN ('SUPPLY','DEMAND','PRODUCTION')),
  scenario_id        uuid NOT NULL REFERENCES {schema}.scenario,
  parent_version_id  uuid REFERENCES {schema}.plan_version,
  label              text NOT NULL,
  status             text NOT NULL DEFAULT 'draft' REFERENCES {schema}.plan_status,
  source_engine      text NOT NULL,
  source_refresh_id  text,
  horizon_start      date,
  horizon_weeks      int,
  summary            jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_by         text NOT NULL,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  UNIQUE (plan_type, scenario_id, source_refresh_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS plan_version_one_of_record
  ON {schema}.plan_version (plan_type) WHERE status IN ('committed','monitored');

CREATE TABLE IF NOT EXISTS {schema}.plan_line (
  plan_line_id       bigserial PRIMARY KEY,
  plan_version_id    uuid NOT NULL REFERENCES {schema}.plan_version ON DELETE CASCADE,
  material           text NOT NULL,
  plant              text NOT NULL,
  material_text      text,
  material_type      text,
  order_type         text,
  week_index         int NOT NULL,
  week_start         date NOT NULL,
  gross_requirement  numeric,
  projected_on_hand  numeric,
  planned_receipt    numeric NOT NULL DEFAULT 0,
  planned_release    numeric NOT NULL DEFAULT 0,
  planning_uom       text,
  primary_supplier   text,
  past_due           boolean,
  override_release   numeric,
  override_reason    text,
  overridden_by      text,
  overridden_at      timestamptz,
  UNIQUE (plan_version_id, material, plant, week_index)
);

CREATE TABLE IF NOT EXISTS {schema}.plan_transition_log (
  log_id           bigserial PRIMARY KEY,
  plan_version_id  uuid NOT NULL REFERENCES {schema}.plan_version,
  action           text NOT NULL,
  from_status      text,
  to_status        text NOT NULL,
  actor            text NOT NULL,
  actor_type       text NOT NULL CHECK (actor_type IN ('human','agent','system')),
  comment          text,
  agent_trace_id   text,
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS {schema}.issue_workflow (
  issue_id         text PRIMARY KEY,
  status           text NOT NULL DEFAULT 'open'
                   CHECK (status IN ('open','acknowledged','in_progress','resolved','dismissed')),
  owner            text,
  plan_version_id  uuid REFERENCES {schema}.plan_version,
  note             text,
  updated_by       text NOT NULL,
  updated_at       timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE {schema}.issue_workflow ADD COLUMN IF NOT EXISTS reported_at timestamptz;   -- when the owner was told about it

CREATE TABLE IF NOT EXISTS {schema}.planner_decision (
  decision_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  issue_id        text NOT NULL,
  option          text NOT NULL CHECK (option IN ('EXPEDITE','DELAY','RESET')),
  label           text NOT NULL,
  title           text,
  material        text NOT NULL,
  plant           text NOT NULL,
  due_week_start  date NOT NULL,
  accepted_week_start date,
  qty             numeric NOT NULL,
  moves           jsonb NOT NULL DEFAULT '[]'::jsonb,
  note            text,
  decided_by      text NOT NULL,
  db_user         text NOT NULL DEFAULT session_user,
  decided_at      timestamptz NOT NULL DEFAULT now()
);

-- Who may approve, commit, reject or roll back a plan: database logins of people. Never add a login that an agent uses.
CREATE TABLE IF NOT EXISTS {schema}.approver (
  db_user   text PRIMARY KEY,
  added_by  text NOT NULL DEFAULT session_user,
  added_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS {schema}.refused_transition (
  refusal_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  plan_version_id  uuid NOT NULL,
  action           text NOT NULL,
  from_status      text NOT NULL,
  to_status        text NOT NULL,
  db_user          text NOT NULL DEFAULT session_user,
  claimed_actor    text,
  claimed_type     text,
  comment          text,
  agent_trace_id   text,
  created_at       timestamptz NOT NULL DEFAULT now()
);

-- Every call of the agent's tools app, with its answer. The app may only add rows.
CREATE TABLE IF NOT EXISTS {schema}.agent_tool_call (
  call_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tool       text NOT NULL,
  arguments  jsonb NOT NULL DEFAULT '{}'::jsonb,
  answer     text,
  db_user    text NOT NULL DEFAULT session_user,
  called_at  timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE {schema}.plan_transition_log ADD COLUMN IF NOT EXISTS db_user text;   -- the login behind `actor`; empty in old rows
ALTER TABLE {schema}.plan_transition_log ALTER COLUMN db_user SET DEFAULT session_user;

-- Changes the status of a plan. Returns the new status, or 'refused: ...' if the step needs a person and the login is not an
-- approver. A refusal is an answer and not an error, because an error would also undo its log entry: commit after the call.
-- `p_actor_type` can only lower the caller's rights (an approver's login running a job says 'system'), never raise them.
-- SECURITY DEFINER: callers need EXECUTE on this function and no write access to the tables.
CREATE OR REPLACE FUNCTION {schema}.transition_plan(
    p_plan_version_id uuid, p_to_status text, p_actor text,
    p_actor_type text DEFAULT NULL, p_comment text DEFAULT NULL, p_agent_trace_id text DEFAULT NULL)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
  v_from text; v_plan_type text; v_action text; v_needs_human boolean; r record;
  v_claims_human boolean := coalesce(p_actor_type, 'human') = 'human';
  v_human boolean := v_claims_human AND EXISTS (SELECT 1 FROM {schema}.approver WHERE db_user = session_user);
  v_actor_type text := CASE WHEN v_human THEN 'human' WHEN v_claims_human THEN 'agent' ELSE p_actor_type END;
BEGIN
  SELECT status, plan_type INTO v_from, v_plan_type
    FROM {schema}.plan_version WHERE plan_version_id = p_plan_version_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'plan_version % not found', p_plan_version_id; END IF;

  SELECT action, requires_human INTO v_action, v_needs_human
    FROM {schema}.allowed_transition WHERE from_status = v_from AND to_status = p_to_status;
  IF NOT FOUND THEN RAISE EXCEPTION 'transition % -> % is not allowed', v_from, p_to_status; END IF;
  IF v_needs_human AND NOT v_human THEN
    INSERT INTO {schema}.refused_transition
      (plan_version_id, action, from_status, to_status, claimed_actor, claimed_type, comment, agent_trace_id)
    VALUES (p_plan_version_id, v_action, v_from, p_to_status, p_actor, p_actor_type, p_comment, p_agent_trace_id);
    RETURN format('refused: %s needs a person who is on the approver list (login %s, acting as %s)', v_action, session_user, v_actor_type);
  END IF;

  IF p_to_status = 'committed' THEN
    FOR r IN SELECT plan_version_id, status FROM {schema}.plan_version
              WHERE plan_type = v_plan_type AND status IN ('committed','monitored')
                AND plan_version_id <> p_plan_version_id FOR UPDATE LOOP
      UPDATE {schema}.plan_version SET status = 'superseded', updated_at = now()
       WHERE plan_version_id = r.plan_version_id;
      INSERT INTO {schema}.plan_transition_log (plan_version_id, action, from_status, to_status, actor, actor_type, comment)
      VALUES (r.plan_version_id, 'SUPERSEDE', r.status, 'superseded', 'transition_plan', 'system',
              'superseded by ' || p_plan_version_id);
    END LOOP;
  END IF;

  UPDATE {schema}.plan_version SET status = p_to_status, updated_at = now()
   WHERE plan_version_id = p_plan_version_id;
  INSERT INTO {schema}.plan_transition_log
    (plan_version_id, action, from_status, to_status, actor, actor_type, comment, agent_trace_id)
  VALUES (p_plan_version_id, v_action, v_from, p_to_status, CASE WHEN v_needs_human THEN session_user ELSE p_actor END,
          v_actor_type, p_comment, p_agent_trace_id);
  RETURN p_to_status;
END
$fn$;
REVOKE ALL ON FUNCTION {schema}.transition_plan(uuid, text, text, text, text, text) FROM PUBLIC;
