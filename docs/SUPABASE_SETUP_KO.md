# Supabase 연결 준비 및 이관

## 선택한 기존 프로젝트

- Project ref: `blzdhfkujtwphxbbmvlo`
- URL: `https://blzdhfkujtwphxbbmvlo.supabase.co`
- 접속 설정은 Git에서 제외되는 로컬 `.env`에 저장했다. 키 값은 이 문서에 기록하지 않는다.
- 2026-12-01 읽기 전용 확인: Auth health HTTP 200, `learning_projects` 조회는 HTTP 404 / `PGRST205`(API schema cache에서 테이블을 찾지 못함).
- 사용자가 초기 SQL을 적용한 뒤 11개 `learning_*` 테이블의 익명 조회가 모두 HTTP 401 / `42501`로 바뀐 것을 확인했다. 테이블이 API에 반영되고 익명 권한이 거부됨을 확인한 것이며, 실제 사용자 로그인·계정 간 격리는 아직 실제 Supabase에서 검증하지 않았다.
- 기존 서비스의 Auth 설정이나 테이블을 에이전트가 변경하지 않았다.
- Publishable key로는 DDL을 실행할 수 없다. Supabase 연결을 통한 관리자 권한 또는 Dashboard SQL Editor가 필요하다.

## 현재 구현 범위

중앙 저장 전환의 첫 단계로 다음을 구현했다.

- 11개 학습 테이블의 Postgres 스키마와 사용자별 RLS
- 사용자 JWT로 동작하는 Supabase 조회 어댑터
- 원본을 수정하지 않는 SQLite 이관 사전 점검·스냅샷 생성
- 반복 요청은 허용하고 충돌은 보존하는 원자적 이관 RPC

**기존 MCP와 Worker는 아직 SQLite로 작동한다.** 이메일·비밀번호 로그인과 사용자별 기록 조회 웹 UI를 추가했다. 개발 중 자동 기록의 중앙 전송, 기기 등록, GitHub App, 교재·코드 읽기 학습 UI는 다음 단계다. 스키마 적용만으로 기존 Worker가 클라우드로 전환되지는 않는다.

## 웹 화면 실행

```bash
uv sync --extra web --extra test
uv run --extra web learning-mcp-web --port 8765
```

브라우저에서 `http://127.0.0.1:8765`를 연다. 웹 명령은 기본 `.env`를 읽으며 `--env-file`로 다른 파일을 지정할 수 있다. 기존 프로세스 환경변수가 파일보다 우선한다. Supabase access token을 파일에 수동 입력할 필요는 없다.

- 로그인은 Supabase **프로젝트의 앱 사용자** 계정이다. Supabase Dashboard 관리자 계정의 비밀번호를 넣는 화면이 아니다.
- 비밀번호가 없는 기존 계정은 비밀번호 로그인으로 들어올 수 없다. 프로젝트에 Google 로그인이 활성화되어 있으므로 'Google로 계속하기'를 지원한다. Supabase의 **Authentication → URL Configuration → Redirect URLs**에 `http://127.0.0.1:8765/auth/callback`을 추가해야 한다. 기존 Site URL과 다른 서비스의 Redirect URLs는 유지한다. 외부 배포 시에는 실제 HTTPS origin의 `/auth/callback`을 등록한다.
- Google 로그인은 PKCE(SHA-256)를 사용한다. 검증자는 서버 메모리에 10분만 보관하고, 브라우저에는 HttpOnly·SameSite=Lax의 일회용 시도 ID만 준다. 콜백에서 코드 교환 및 Auth 사용자 확인 후 기존 HttpOnly 세션을 만든다. 만료·재사용·다른 브라우저의 콜백은 거부한다. Google이나 Supabase의 비밀번호를 앱에 입력할 필요는 없다. [PKCE](https://supabase.com/docs/guides/auth/sessions/pkce-flow), [Redirect URLs](https://supabase.com/docs/guides/auth/redirect-urls)
- 계정이 없으면 '계정 만들기'를 선택할 수 있다. 기존 프로젝트의 가입·이메일 인증·SMTP 설정을 그대로 따른다. 가입이 꺼져 있으면 관리자에게 확인해야 한다.
- 확인 메일의 링크는 기존 프로젝트에 설정된 사이트로 돌아갈 수 있다. 이메일 인증 후 이 학습 화면으로 돌아와 로그인하면 된다. 기존 서비스의 Site URL이나 메일 템플릿은 자동 변경하지 않는다.
- '이메일 인증이 필요할 수 있습니다'는 세션 없는 가입 응답에 대한 일반 안내다. 메일 배달을 확인한 메시지가 아니다. 기본 SMTP의 수신자·발송 횟수 제한, 기존 계정 여부 및 실제 발송 결과는 관리자 Auth 로그에서 확인해야 한다. 앱은 알려진 인증 오류 코드만 보존해 발송 제한·미허용 주소·가입 비활성화·인증 미완료를 구분하며 이메일 주소나 원본 오류 본문은 노출하지 않는다. [SMTP 제한](https://supabase.com/docs/guides/auth/auth-smtp)
- 로그인 후 실제 프로젝트 수·기능 수·검증된 리뷰 수와 기록을 조회한다. 초기 데이터가 없으면 빈 상태가 정상이다.
- 프로젝트 선택은 해당 프로젝트의 기능 기록으로 연결된다. 종류별 기록 조회·페이지 탐색·상세 열기·설정·로그아웃을 제공한다.
- 토큰은 서버 메모리의 세션에만 보관하고 브라우저에는 무작위 HttpOnly cookie만 제공한다. 비밀번호와 토큰은 응답·로그·localStorage에 저장하지 않는다. 세션 갱신과 소유자 재확인을 수행한다.
- 이번 실행기는 단일 프로세스용이다. 서버 재시작 시 로그아웃되며 최대 로그인 수명은 하루다. 외부 배포는 HTTPS origin을 `LEARNING_MCP_WEB_PUBLIC_URL`로 설정해야 한다. 다중 Worker 배포에는 공유 세션 저장소와 별도 운영 구성을 추가해야 한다.
- 아직 인터넷에 배포하지 않았다. 다른 컴퓨터에서는 같은 중앙 Supabase를 사용해 앱을 실행할 수 있지만, 어디서든 같은 웹 주소를 열려면 중앙 웹 서버 배포가 필요하다.

`learning_*` 테이블은 기존 ID를 사용자 범위에서 보존하는 초기 이관 모델이다. 현재는 조회·초기 이관 권한만 제공하며, 갱신·삭제·실시간 동기화는 아직 허용하지 않는다. migration 파일은 순서대로 한 번만 적용한다.

## 실제 연동 시 필요한 정보

1. 사용할 Supabase 프로젝트를 선택하거나 생성한다.
2. Project URL과 Publishable key(`sb_publishable_...`)를 준비한다.
3. SQL migration 내용을 확인한 뒤 Dashboard SQL Editor 또는 Supabase CLI로 적용한다.

적용할 파일(번호 순서대로): [`supabase/migrations/`](../supabase/migrations/)의 `202612010001` ~ `202612010005`.

`202612010005_device_scoped_ids.sql`부터 기능·결정·리뷰 등 로컬 순번 ID를 쓰는 테이블은 `(owner_id, device_id, id)`로 구분된다. 두 기기가 같은 `F-YYYYMMDD-NNN`/정수 ID를 만들어도 서로 덮어쓰지 않는다. `projects`·`concepts`는 기기 간에 공유된다. 적용 전 이미 올라가 있던 행은 `device_id = 'legacy'`가 되며, 같은 기기에서 다시 동기화하면 legacy 행과 새 기기 행이 중복으로 보인다. 이 migration을 적용한 뒤에는 클라이언트도 함께 업데이트해야 한다(구버전 단일 인자 RPC는 삭제됨).

이 작업은 프로젝트에 11개 테이블과 함수를 추가한다. 실제 프로젝트의 기존 테이블은 변경하지 않는다. 같은 이름의 테이블이 있으면 먼저 충돌을 확인한다. private Storage와 Auth 로그인 UI는 아직 구성하지 않았다.

Publishable key는 앱 식별용이며 로그인한 사용자의 권한을 대신하지 않는다. DB 암호나 secret/service-role 키는 이 클라이언트에 필요하지 않다. [Supabase API 키](https://supabase.com/docs/guides/getting-started/api-keys), [RLS](https://supabase.com/docs/guides/database/postgres/row-level-security)

## 외부 전송 없이 기존 DB 점검

기본 DB는 `LEARNING_MCP_DB` 또는 `<LEARNING_MCP_HOME>/data/learning.db`다. 현재 checkout에는 `data/learning.db`가 없으므로 실제 운영 DB 위치를 확인해야 한다. 없는 파일은 자동으로 만들지 않는다.

```bash
uv run learning-mcp-cloud prepare --source /absolute/path/to/learning.db
```

이 명령은 네트워크에 접속하지 않고 테이블별 원본/내보낼 행 수, 제외된 기록 수, hash만 출력한다. 원본은 read-only로 열고 SQLite backup API로 일관된 임시 사본을 만든다. 레거시 컬럼 보강은 임시 사본에서만 수행한다.

검토할 파일 생성:

```bash
uv run learning-mcp-cloud prepare \
  --source /absolute/path/to/learning.db \
  --output /absolute/private/path/learning-snapshot.json
```

- 출력은 권한 `0600`으로 만들며 기존 파일을 덮어쓰지 않는다.
- JSON 필드는 JSON 값으로 변환하고 기존 secret redaction을 적용한다. 자동 필터는 모든 비밀값을 찾아낸다는 보장이 없으므로 전송 전에 파일을 확인한다.
- 대화·Git snapshot evidence와 모든 events는 기본 제외한다. 포함하려면 `--include-private-evidence`를 명시한다.
- sessions, jobs, runtime_state, project_roots는 로컬 상태이므로 이관하지 않는다. 과거 feature의 project_root와 Obsidian 경로는 역사적 메타데이터로 보존하며 서버가 해당 경로를 열지 않는다.
- 코드·대화 증거를 제외하면 일부 리뷰 ref는 클라우드에 없을 수 있다. 기존 verified 상태는 원본의 상태를 보존한 것이며, 이관 자체가 재검증을 뜻하지 않는다.
- snapshot에는 코드와 개발 경험이 들어갈 수 있다. 공개 저장소에 커밋하지 않는다.

## 연결 점검 및 명시적 업로드

`.env.example`에 설정 이름을 제공한다. CLI는 환경변수를 읽고 `.env`를 자동 로드하지 않는다. 실행 환경의 비밀 설정을 사용한다. 키·토큰을 명령행 인자나 채팅에 넣지 않는다.

`check`와 `import` CLI에는 **해당 프로젝트에서 로그인한 사용자의 유효한 access token**이 필요하다. 웹 로그인 세션은 서버 메모리에서 관리하며 CLI와 공유하지 않는다. 현재 이관 CLI는 세션을 만들거나 자동 갱신하지 않는다. 만료되면 다시 로그인해야 한다.

```bash
uv run learning-mcp-cloud check
uv run learning-mcp-cloud import /absolute/private/path/learning-snapshot.json
```

`check`는 Auth에서 사용자를 확인하고 RLS 아래에서 프로젝트를 조회한다. 데이터를 쓰지 않는다. `import`는 파일 hash를 검증하고 모든 테이블을 한 RPC 트랜잭션에서 가져온다. 실패하면 전체 롤백하며 HTTP 원문·토큰을 출력하지 않는다.

동일한 스냅샷 재실행은 허용한다. 같은 사용자에게 같은 ID가 있지만 내용이 다르면 자동 병합·덮어쓰기 없이 실패한다. 서로 다른 기기에서 별도로 만들어진 DB의 ID 충돌도 이 방식으로 차단한다. 지속적인 동기화는 별도의 버전·기기 ID 프로토콜로 추가해야 한다.

## 검증 방법

단위·기존 회귀 테스트:

```bash
uv run --extra web --extra test python -m unittest discover -s tests -v
```

`tests/cloud_postgres.sql`은 **비어 있는 임시 PostgreSQL 전용** 테스트다. Supabase의 Auth 최소 모델을 만들어 실제 테이블·RLS·RPC를 검증하므로 운영 Supabase에 실행하지 않는다. 모든 migration을 순서대로 이어 붙여 컨테이너의 `/tmp/learning-cloud.sql`에 복사한 뒤 테스트 파일을 psql로 실행한다. 실제 Supabase의 Auth·Data API 연결 검증은 프로젝트 연결 후 별도로 수행한다.

확인 항목: 익명 접근 거부, 다른 계정 조회·쓰기 거부, 소유권 위조 거부, 계정 간 FK 연결 거부, 재시도, 충돌 시 전체 롤백, 알 수 없는 컬럼 거부.
