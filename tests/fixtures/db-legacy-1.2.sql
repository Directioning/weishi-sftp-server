-- 唯识科技SFTP 1.2.x 时代的数据库结构（历史格式固定样本，勿改）
-- 用途：tests/test_2121_schema_history.py 把这份样本建成一个「老库」，
--       再跑数据库结构迁移，验证老库能升到当前版本且数据不丢、列不落后。
-- 之所以用 .sql 文本而不是 .sqlite3 二进制：样本能在代码评审里逐行看清楚，
--       git diff 里也是纯文本，不会被当成「无法审查的二进制附件」。
-- 注意：这里故意只写 1.2.x 当时真实存在的列，多一列都会让「补列」失效，
--       少一列则会被测出来（这正是这份样本要守的东西）。

CREATE TABLE groups (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    root_dir      TEXT NOT NULL,
    permissions   INTEGER NOT NULL DEFAULT 7,
    quota_mb      INTEGER NOT NULL DEFAULT 0,
    description   TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);

CREATE TABLE users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    group_id      INTEGER,
    password_hash TEXT NOT NULL,
    perm_mode     TEXT NOT NULL DEFAULT 'inherit',
    permissions   INTEGER NOT NULL DEFAULT 0,
    enabled       INTEGER NOT NULL DEFAULT 1,
    ip_allowlist  TEXT NOT NULL DEFAULT '',
    max_sessions  INTEGER NOT NULL DEFAULT 0,
    note          TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    last_login    TEXT
);

CREATE TABLE audit_logs (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL,
    event    TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    ip       TEXT NOT NULL DEFAULT '',
    path     TEXT NOT NULL DEFAULT '',
    detail   TEXT NOT NULL DEFAULT '',
    success  INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE admins (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    last_login    TEXT,
    created_at    TEXT NOT NULL
);

-- ---------------- 样本数据（升级后必须原样保住） ----------------
INSERT INTO groups(id, name, root_dir, permissions, quota_mb, description, created_at)
VALUES(1, '财务共享', 'D:\SFTP-Root\finance', 7, 0, '1.2.x 迁移过来的老组', '2021-06-01 09:00:00');

INSERT INTO users(id, username, group_id, password_hash, perm_mode, permissions, enabled,
                  ip_allowlist, max_sessions, note, created_at, updated_at, last_login)
VALUES(1, 'laozhang', 1, 'pbkdf2$legacy$hash', 'inherit', 0, 1, '', 0,
       '1.2.x 老账号', '2021-06-01 09:05:00', '2021-06-01 09:05:00', '2021-06-02 08:30:00');
INSERT INTO users(id, username, group_id, password_hash, perm_mode, permissions, enabled,
                  ip_allowlist, max_sessions, note, created_at, updated_at, last_login)
VALUES(2, 'laoli', 1, 'pbkdf2$legacy$hash2', 'custom', 7, 1, '10.0.6.0/24', 2,
       '', '2021-06-03 10:00:00', '2021-07-01 11:00:00', NULL);

INSERT INTO admins(id, username, password_hash, last_login, created_at)
VALUES(1, 'admin', 'pbkdf2$legacy$adminhash', '2021-07-01 09:00:00', '2021-06-01 08:00:00');

INSERT INTO settings(key, value) VALUES('ftp_enabled', '1');
INSERT INTO settings(key, value) VALUES('theme', 'dark');

INSERT INTO audit_logs(id, ts, event, username, ip, path, detail, success)
VALUES(1, '2021-06-02 08:30:01', 'login', 'laozhang', '10.0.6.20', '', '登录成功', 1);
INSERT INTO audit_logs(id, ts, event, username, ip, path, detail, success)
VALUES(2, '2021-06-02 08:31:00', 'upload', 'laozhang', '10.0.6.20', '/报表/6月.xlsx', '写入 8192 字节', 1);
INSERT INTO audit_logs(id, ts, event, username, ip, path, detail, success)
VALUES(3, '2021-06-02 08:35:00', 'login_denied', 'laoli', '10.0.6.21', '', '口令错误', 0);
