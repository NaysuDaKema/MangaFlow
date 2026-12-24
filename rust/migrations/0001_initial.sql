-- MangaFlow v2 — начальная схема (этап E2).
--
-- Сгенерировано из SQLAlchemy-метаданных Python-версии, а не написано руками:
-- ручной DDL неизбежно расходится с моделями, и расхождение всплывает уже в
-- проде. Паритет стережёт tests/schema_parity.py.
--
-- Таблиц: 27 — ровно те, что перечислены в docs/CONTRACTS.md.
--
-- Намеренно НЕ включены таблицы-легаси v1 (cached_chapters, cached_titles, downloads, favorites, profiles, settings, source_configs, translation_cache):
-- их роль перешла к library/bookmarks/subscriptions, и тащить их в схему v2
-- значило бы узаконить два источника правды для одних и тех же данных.

CREATE TABLE titles (
	id VARCHAR(255) NOT NULL, 
	primary_source_id VARCHAR(64) NOT NULL, 
	native_id VARCHAR(255) NOT NULL, 
	external_ids JSONB NOT NULL, 
	title VARCHAR(512) NOT NULL, 
	alt_titles JSONB NOT NULL, 
	cover_url TEXT, 
	description TEXT, 
	content_type VARCHAR(32), 
	status VARCHAR(32), 
	year INTEGER, 
	original_language VARCHAR(16), 
	rating FLOAT, 
	genres JSONB NOT NULL, 
	tags JSONB NOT NULL, 
	authors JSONB NOT NULL, 
	artists JSONB NOT NULL, 
	chapters_count INTEGER, 
	source_url TEXT, 
	is_merged BOOLEAN NOT NULL, 
	fetched_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_titles_source_native UNIQUE (primary_source_id, native_id)
);
CREATE INDEX ix_titles_external_ids ON titles USING gin (external_ids);
CREATE INDEX ix_titles_title_lower ON titles (lower(title));

CREATE TABLE chapters (
	id VARCHAR(255) NOT NULL, 
	title_id VARCHAR(255) NOT NULL, 
	source_id VARCHAR(64) NOT NULL, 
	native_id VARCHAR(255) NOT NULL, 
	number NUMERIC(12, 3), 
	volume INTEGER, 
	title VARCHAR(512), 
	language VARCHAR(16), 
	pages_count INTEGER, 
	published_at TIMESTAMP WITH TIME ZONE, 
	uploader VARCHAR(255), 
	page_list JSONB NOT NULL, 
	fetched_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	merged_from_title_id VARCHAR(255), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_chapters_source_native UNIQUE (source_id, native_id), 
	FOREIGN KEY(title_id) REFERENCES titles (id) ON DELETE CASCADE
);
CREATE INDEX ix_chapters_title_number ON chapters (title_id, number DESC);

CREATE TABLE pages_cache (
	chapter_id VARCHAR(255) NOT NULL, 
	page_index INTEGER NOT NULL, 
	url TEXT NOT NULL, 
	width INTEGER, 
	height INTEGER, 
	image_sha256 VARCHAR(64), 
	cached_path TEXT, 
	fetched_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (chapter_id, page_index)
);

CREATE TABLE users_local (
	id VARCHAR(64) NOT NULL, 
	device_id VARCHAR(64) NOT NULL, 
	nickname VARCHAR(120), 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	last_seen_at TIMESTAMP WITH TIME ZONE, 
	settings JSONB NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (device_id)
);

CREATE TABLE library (
	profile_id VARCHAR(64) NOT NULL, 
	title_id VARCHAR(255) NOT NULL, 
	snapshot JSONB NOT NULL, 
	added_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	deleted BOOLEAN NOT NULL, 
	PRIMARY KEY (profile_id, title_id), 
	FOREIGN KEY(profile_id) REFERENCES users_local (id) ON DELETE CASCADE
);

CREATE TABLE history (
	id SERIAL NOT NULL, 
	profile_id VARCHAR(64) NOT NULL, 
	title_id VARCHAR(255) NOT NULL, 
	chapter_id VARCHAR(255), 
	title_name VARCHAR(512), 
	cover_url TEXT, 
	chapter_number FLOAT, 
	page INTEGER NOT NULL, 
	pages_count INTEGER, 
	progress FLOAT, 
	device_id VARCHAR(64), 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_history_profile_title UNIQUE (profile_id, title_id), 
	FOREIGN KEY(profile_id) REFERENCES profiles (id) ON DELETE CASCADE
);
CREATE INDEX ix_history_profile_id ON history (profile_id);
CREATE INDEX ix_history_profile_updated ON history (profile_id, updated_at DESC);
CREATE INDEX ix_history_title_id ON history (title_id);

CREATE TABLE bookmarks (
	id SERIAL NOT NULL, 
	profile_id VARCHAR(64) NOT NULL, 
	chapter_id VARCHAR(255) NOT NULL, 
	title_id VARCHAR(255), 
	snapshot JSONB NOT NULL, 
	note TEXT, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_bookmark_profile_chapter UNIQUE (profile_id, chapter_id), 
	FOREIGN KEY(profile_id) REFERENCES profiles (id) ON DELETE CASCADE
);
CREATE INDEX ix_bookmarks_chapter_id ON bookmarks (chapter_id);
CREATE INDEX ix_bookmarks_profile_id ON bookmarks (profile_id);
CREATE INDEX ix_bookmarks_title_id ON bookmarks (title_id);

CREATE TABLE subscriptions (
	profile_id VARCHAR(64) NOT NULL, 
	title_id VARCHAR(255) NOT NULL, 
	notify_mode VARCHAR(32) NOT NULL, 
	chapters_filter JSONB NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	last_notified_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (profile_id, title_id), 
	FOREIGN KEY(profile_id) REFERENCES users_local (id) ON DELETE CASCADE
);

CREATE TABLE known_titles (
	source_id VARCHAR(64) NOT NULL, 
	native_id VARCHAR(255) NOT NULL, 
	external_ids JSONB NOT NULL, 
	normalized_title VARCHAR(512) NOT NULL, 
	title_id VARCHAR(255), 
	first_seen_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	last_seen_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (source_id, native_id)
);
CREATE INDEX ix_known_titles_normalized_title ON known_titles (normalized_title);

CREATE TABLE known_chapters (
	source_id VARCHAR(64) NOT NULL, 
	native_id VARCHAR(255) NOT NULL, 
	title_id VARCHAR(255) NOT NULL, 
	number NUMERIC(12, 3), 
	language VARCHAR(16), 
	content_hash VARCHAR(64), 
	first_seen_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	is_new BOOLEAN NOT NULL, 
	merged_from_title_id VARCHAR(255), 
	PRIMARY KEY (source_id, native_id)
);
CREATE INDEX ix_known_chapters_title_first_seen ON known_chapters (title_id, first_seen_at DESC);

CREATE TABLE sync_state (
	profile_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(32) NOT NULL, 
	key VARCHAR(255) NOT NULL, 
	revision BIGINT NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	device_id VARCHAR(64) NOT NULL, 
	deleted BOOLEAN NOT NULL, 
	conflict BOOLEAN NOT NULL, 
	data JSONB NOT NULL, 
	PRIMARY KEY (profile_id, kind, key), 
	FOREIGN KEY(profile_id) REFERENCES users_local (id) ON DELETE CASCADE
);
CREATE INDEX ix_sync_state_profile_revision ON sync_state (profile_id, revision);

CREATE TABLE plugins (
	id VARCHAR(64) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	version VARCHAR(32) NOT NULL, 
	api_version VARCHAR(16) NOT NULL, 
	author VARCHAR(120), 
	description TEXT, 
	source_url TEXT, 
	runtime VARCHAR(16) NOT NULL, 
	manifest JSONB NOT NULL, 
	integrity_hash VARCHAR(80) NOT NULL, 
	module_path TEXT NOT NULL, 
	allowed_domains JSONB NOT NULL, 
	permissions JSONB NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	builtin BOOLEAN NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	last_error TEXT, 
	installed_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE translations_cache (
	page_hash VARCHAR(128) NOT NULL, 
	page_url TEXT NOT NULL, 
	engine VARCHAR(32) NOT NULL, 
	source_lang VARCHAR(16) NOT NULL, 
	target_lang VARCHAR(16) NOT NULL, 
	render_mode VARCHAR(16) NOT NULL, 
	title_id VARCHAR(255), 
	chapter_id VARCHAR(255), 
	blocks JSONB NOT NULL, 
	width INTEGER NOT NULL, 
	height INTEGER NOT NULL, 
	bytes INTEGER NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	last_hit_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (page_hash)
);
CREATE INDEX ix_translations_cache_title_chapter ON translations_cache (title_id, chapter_id);

CREATE TABLE source_settings (
	source_id VARCHAR(64) NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	config JSONB NOT NULL, 
	concurrency INTEGER, 
	request_delay_ms INTEGER, 
	healthy BOOLEAN, 
	degraded_until TIMESTAMP WITH TIME ZONE, 
	last_checked_at TIMESTAMP WITH TIME ZONE, 
	last_error TEXT, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (source_id)
);

CREATE TABLE dedup_candidates (
	id VARCHAR(64) NOT NULL, 
	left_title_id VARCHAR(255) NOT NULL, 
	right_title_id VARCHAR(255) NOT NULL, 
	score FLOAT NOT NULL, 
	method VARCHAR(32) NOT NULL, 
	evidence JSONB NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	resolved_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_dedup_candidate_pair UNIQUE (left_title_id, right_title_id)
);

CREATE TABLE title_merges (
	id VARCHAR(64) NOT NULL, 
	canonical_title_id VARCHAR(255) NOT NULL, 
	merged_title_ids JSONB NOT NULL, 
	score FLOAT, 
	method VARCHAR(32) NOT NULL, 
	performed_by VARCHAR(120), 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	reverted_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id)
);

CREATE TABLE update_jobs (
	id VARCHAR(64) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	started_at TIMESTAMP WITH TIME ZONE, 
	finished_at TIMESTAMP WITH TIME ZONE, 
	sources_total INTEGER, 
	sources_ok INTEGER, 
	sources_failed INTEGER, 
	new_titles INTEGER, 
	new_chapters INTEGER, 
	error TEXT, 
	triggered_by VARCHAR(120), 
	PRIMARY KEY (id)
);

CREATE TABLE update_events (
	id VARCHAR(64) NOT NULL, 
	profile_id VARCHAR(64), 
	kind VARCHAR(32) NOT NULL, 
	title_id VARCHAR(255) NOT NULL, 
	chapter_id VARCHAR(255), 
	payload JSONB NOT NULL, 
	detected_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	notified BOOLEAN NOT NULL, 
	acknowledged_at TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id)
);
CREATE INDEX ix_update_events_profile_detected ON update_events (profile_id, detected_at DESC);

CREATE TABLE job_locks (
	name VARCHAR(128) NOT NULL, 
	owner VARCHAR(128) NOT NULL, 
	acquired_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (name)
);

CREATE TABLE sync_devices (
	id VARCHAR(64) NOT NULL, 
	profile_id VARCHAR(64) NOT NULL, 
	device_name VARCHAR(120), 
	platform VARCHAR(32), 
	last_seen_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	last_revision BIGINT NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE sync_conflicts (
	id VARCHAR(64) NOT NULL, 
	profile_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(32) NOT NULL, 
	key VARCHAR(255) NOT NULL, 
	device_a VARCHAR(64) NOT NULL, 
	device_b VARCHAR(64) NOT NULL, 
	data_a JSONB NOT NULL, 
	data_b JSONB NOT NULL, 
	detected_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	resolved_at TIMESTAMP WITH TIME ZONE, 
	resolution VARCHAR(32), 
	PRIMARY KEY (id)
);

CREATE TABLE sync_log (
	revision BIGSERIAL NOT NULL, 
	profile_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(32) NOT NULL, 
	key VARCHAR(255) NOT NULL, 
	device_id VARCHAR(64) NOT NULL, 
	op VARCHAR(16) NOT NULL, 
	at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (revision)
);

CREATE TABLE plugin_configs (
	plugin_id VARCHAR(64) NOT NULL, 
	key VARCHAR(128) NOT NULL, 
	value JSONB NOT NULL, 
	is_secret BOOLEAN NOT NULL, 
	PRIMARY KEY (plugin_id, key), 
	FOREIGN KEY(plugin_id) REFERENCES plugins (id) ON DELETE CASCADE
);

CREATE TABLE plugin_audit (
	id BIGSERIAL NOT NULL, 
	plugin_id VARCHAR(64) NOT NULL, 
	at TIMESTAMP WITH TIME ZONE NOT NULL, 
	method VARCHAR(32), 
	domain VARCHAR(255), 
	url_host VARCHAR(255), 
	status_code INTEGER, 
	duration_ms INTEGER, 
	fuel_used BIGINT, 
	memory_peak_bytes BIGINT, 
	ok BOOLEAN NOT NULL, 
	error_code VARCHAR(64), 
	bytes_in INTEGER, 
	bytes_out INTEGER, 
	PRIMARY KEY (id)
);
CREATE INDEX ix_plugin_audit_plugin_at ON plugin_audit (plugin_id, at DESC);

CREATE TABLE secrets (
	scope VARCHAR(128) NOT NULL, 
	key VARCHAR(128) NOT NULL, 
	value_encrypted BYTEA NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (scope, key)
);

CREATE TABLE glossaries (
	title_id VARCHAR(255) NOT NULL, 
	source_term VARCHAR(255) NOT NULL, 
	target_term VARCHAR(255) NOT NULL, 
	case_sensitive BOOLEAN NOT NULL, 
	note TEXT, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (title_id, source_term)
);

CREATE TABLE reader_settings_per_series (
	profile_id VARCHAR(64) NOT NULL, 
	title_id VARCHAR(255) NOT NULL, 
	mode VARCHAR(16), 
	fit VARCHAR(16), 
	brightness FLOAT, 
	rtl BOOLEAN, 
	preload_count INTEGER, 
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (profile_id, title_id), 
	FOREIGN KEY(profile_id) REFERENCES users_local (id) ON DELETE CASCADE
);
