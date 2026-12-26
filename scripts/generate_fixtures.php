<?php

declare(strict_types=1);

/**
 * Writes tests/fixtures/php-reference.json by RUNNING particle-academy/fancy-git-gitlab.
 *
 *     php scripts/generate_fixtures.php ../fancy-git-gitlab-php
 *
 * Three sections. `rows`: a provider call, the responses a fake GitLab gives, and
 * what the PHP adapter sent and returned (or threw). `baseUrls`: what
 * GitLabClient::normalizeBaseUrl() makes of a URL, or the error it gives.
 * `projectPaths`: GitLabClient::projectPath(). Nothing here is computed by the
 * Python port. Bodies start from ProviderContractTest.php's mergeRequest() and
 * pipeline() and vary one field at a time.
 *
 * Every token here is fake.
 */

use FancyGit\Error\GitException;
use FancyGit\GitLab\GitLabClient;
use FancyGit\GitLab\GitLabProvider;
use FancyGit\GitLab\TokenType;
use GuzzleHttp\Client;
use GuzzleHttp\Exception\ConnectException;
use GuzzleHttp\Handler\MockHandler;
use GuzzleHttp\HandlerStack;
use GuzzleHttp\Middleware;
use GuzzleHttp\Psr7\Request;
use GuzzleHttp\Psr7\Response;

$source = $argv[1] ?? null;
if ($source === null || ! is_file("$source/vendor/autoload.php")) {
    fwrite(STDERR, "usage: php scripts/generate_fixtures.php <fancy-git-gitlab-php checkout with vendor/>\n");
    exit(2);
}
require "$source/vendor/autoload.php";
error_reporting(E_ALL & ~E_WARNING & ~E_DEPRECATED);

const TOKEN = 'gl-fake-token-0001';
const REF = ['provider' => 'gitlab', 'owner' => 'group/team', 'name' => 'app'];
const MR = ['id' => 9001, 'iid' => 7, 'project_id' => 42, 'title' => 'Add the thing', 'description' => 'Adds it.', 'state' => 'opened', 'draft' => false, 'web_url' => 'https://gitlab.com/group/team/app/-/merge_requests/7', 'source_branch' => 'feature', 'target_branch' => 'main', 'author' => ['id' => 1, 'username' => 'ada', 'name' => 'Ada'], 'merge_status' => 'can_be_merged', 'created_at' => '2026-09-01T10:00:00.000Z', 'updated_at' => '2026-09-02T11:00:00.000Z'];
const PROJECT = ['id' => 42, 'web_url' => 'https://gitlab.com/group/team/app', 'default_branch' => 'main', 'visibility' => 'private', 'description' => 'An app'];
const COMMIT = ['id' => 'b2c3d4e5f6', 'short_id' => 'b2c3d4e5', 'title' => 'Add the thing', 'message' => "Add the thing\n\nLonger.", 'author_name' => 'Ada', 'author_email' => 'ada@example.test', 'authored_date' => '2026-09-01T09:00:00.000Z', 'parent_ids' => ['a1']];

function pipeline(int $id, string $status): array
{
    return ['id' => $id, 'iid' => $id - 100, 'project_id' => 42, 'sha' => 'a1b2c3d', 'ref' => 'feature', 'status' => $status, 'source' => 'push', 'web_url' => "https://gitlab.com/group/team/app/-/pipelines/{$id}", 'created_at' => '2026-09-01T10:00:00.000Z', 'updated_at' => '2026-09-01T10:05:00.000Z'];
}

function json(mixed $body, int $status = 200, array $headers = []): array
{
    return ['status' => $status, 'body' => json_encode($body, JSON_THROW_ON_ERROR | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE), 'headers' => ['Content-Type' => 'application/json'] + $headers];
}

function raw(int $status, string $body, array $headers = []): array
{
    return ['status' => $status, 'body' => $body, 'headers' => $headers];
}

function failure(Throwable $e): array
{
    return $e instanceof GitException
        ? ['class' => 'GitException', 'code' => $e->errorCode->value, 'message' => $e->getMessage(), 'exitCode' => $e->getCode()]
        : ['class' => get_class($e), 'message' => $e->getMessage()];
}

function run(array $case): array
{
    $history = [];
    $queue = array_map(static fn (array $r) => isset($r['connect'])
        ? new ConnectException($r['connect'], new Request('GET', 'https://gitlab.com'))
        : new Response($r['status'], $r['headers'], $r['body']), $case['responses']);
    $stack = HandlerStack::create(new MockHandler($queue));
    $stack->push(Middleware::history($history));

    $row = $case;
    foreach ($row['responses'] as $i => $r) {
        if (! isset($r['connect'])) {
            $row['responses'][$i]['reason'] = (new Response($r['status']))->getReasonPhrase();
        }
    }
    try {
        $client = new GitLabClient($case['baseUrl'] ?? GitLabClient::GITLAB_COM, array_key_exists('token', $case) ? $case['token'] : TOKEN, TokenType::from($case['tokenType'] ?? 'access_token'), new Client(['handler' => $stack]));
        $row['result'] = (new GitLabProvider($client))->{$case['call']}(...$case['args']);
    } catch (Throwable $e) {
        $row['error'] = failure($e);
    }
    $row['requests'] = array_map(static function (array $entry): array {
        $request = $entry['request'];
        $headers = [];
        foreach (['Accept', 'Authorization', 'Content-Type', 'PRIVATE-TOKEN', 'JOB-TOKEN', 'User-Agent'] as $name) {
            if ($request->hasHeader($name)) {
                $headers[$name] = $request->getHeaderLine($name);
            }
        }
        $body = (string) $request->getBody();

        return ['method' => $request->getMethod(), 'url' => (string) $request->getUri(), 'headers' => $headers, 'json' => $body === '' ? null : json_decode($body, true)];
    }, $history);

    return $row;
}

$cases = [];
$add = static function (string $call, array $args, array $responses, array $extra = []) use (&$cases): void {
    $cases[] = ['call' => $call, 'args' => $args, 'responses' => $responses] + $extra;
};

// identify, on gitlab.com, a self-managed host and a relative URL root.
$urls = [
    'git@gitlab.com:group/app.git', 'git@gitlab.com:group/sub/app.git', 'https://gitlab.com/group/sub/app.git', 'https://gitlab.com/group/app',
    'ssh://git@gitlab.com/group/app.git', 'git@gitlab.com:app.git', 'git@github.com:group/app.git', 'git@GITLAB.COM:group/app.git', "git@gitlab.com:group/app.git\n",
    'git@gitlab.com:0/app.git', 'git@gitlab.com:group/0', 'git@gitlab.com:../app.git', 'git@gitlab.com:group/../app.git',
    'git@gitlab.example.com:group/app.git', 'https://gitlab.example.com/group/app.git', 'https://gitlab.example.com:8443/group/app.git',
    'https://example.com/gitlab/group/app.git', 'git@example.com:group/app.git', 'HTTPS://example.com/gitlab/group/app.git', 'https://example.com/gitlabx/group/app.git',
    'https://example.com/gitlab/app.git', '',
];
foreach (['https://gitlab.com', 'https://gitlab.example.com', 'https://example.com/gitlab'] as $base) {
    foreach ($urls as $url) {
        $add('identify', [['name' => 'origin', 'fetchUrl' => $url]], [], ['baseUrl' => $base]);
    }
}

// repository, and refs that name another instance.
$add('repository', [REF], [json(PROJECT)]);
foreach (['public', 'internal', 'private', null] as $visibility) {
    $add('repository', [REF], [json(['visibility' => $visibility] + PROJECT)]);
}
foreach (['', null, '0'] as $description) {
    $add('repository', [REF], [json(['description' => $description] + PROJECT)]);
}
foreach ([['group', 'app'], ['a b', 'c d'], ['ü', 'ß'], ['g/s/t', 'app'], ['..', 'app'], ['group', '..'], ['.', 'app'], ['g', 'a%2F'], ['', 'app'], ['  ', 'app'], ['g', '.git'], ['~u', 'x+y']] as [$owner, $name]) {
    $add('repository', [['provider' => 'gitlab', 'owner' => $owner, 'name' => $name]], [json(PROJECT)]);
}
foreach (['https://gitlab.com', 'https://gitlab.com/', 'https://GITLAB.com', 'https://gitlab.com:443', 'https://gitlab.example.com', 'http://gitlab.com', ''] as $theirs) {
    $add('repository', [REF + ['baseUrl' => $theirs]], [json(PROJECT)]);
}
$add('repository', [REF], [json(PROJECT)], ['baseUrl' => 'https://example.com/gitlab']);
$add('repository', [REF + ['baseUrl' => 'https://example.com/gitlab/']], [json(PROJECT)], ['baseUrl' => 'https://example.com/gitlab']);
// Token types and anonymous.
foreach (['access_token', 'oauth', 'ci_job'] as $type) {
    $add('repository', [REF], [json(PROJECT)], ['tokenType' => $type]);
}
$add('repository', [REF], [json(PROJECT)], ['token' => null]);
foreach (['', ' ', "tok\nen", 'tök'] as $token) {
    $add('repository', [REF], [json(PROJECT)], ['token' => $token]);
}

// listReviews.
foreach ([[], ['state' => 'open'], ['state' => 'merged'], ['state' => 'closed'], ['state' => 'draft'], ['state' => 'all'], ['limit' => 0], ['limit' => -5], ['limit' => 100], ['limit' => 101], ['limit' => '7x'], ['cursor' => '2'], ['cursor' => 3], ['cursor' => '0'], ['cursor' => '01'], ['cursor' => 'abc'], ['cursor' => ''], ['cursor' => '12345678901'], ['cursor' => '1234567890'], ['cursor' => null], ['cursor' => true], ['cursor' => '2 ']] as $query) {
    $add('listReviews', [REF, $query], [json([MR])]);
}
foreach ([null, 0, -5, 1, 9, 10, 11, 49, 50, 51, 99, 100, 101, 5000, 7.9, 0.5, '20', '-3', '500', '99999999999999999999', 'abc', '7x', '', ' 7', '7.5', "7\n", '30&state=MERGED', true, false, [5], []] as $limit) {
    $add('listReviews', [REF, ['limit' => $limit]], [json([MR])]);
}
foreach ([['state' => null], ['state' => ''], ['state' => 'open', 'cursor' => '2', 'limit' => 20]] as $query) {
    $add('listReviews', [REF, $query], [json([MR])]);
}
foreach ([[], ['X-Next-Page' => '2'], ['X-Next-Page' => ''], ['X-Next-Page' => ' 3 '], ['X-Next-Page' => '0'], ['X-Next-Page' => 'x'], ['X-Total' => '41'], ['X-Total' => ''], ['X-Total' => '4x'], ['X-Total' => ' 9 '], ['X-Total' => '-1'], ['X-Next-Page' => '2', 'X-Total' => '2']] as $headers) {
    $add('listReviews', [REF, []], [json([MR], 200, $headers)]);
}
$add('listReviews', [REF, []], [json(['not' => 'a list'])]);
$add('listReviews', [REF, []], [json([MR, ['state' => 'merged'] + MR, ['state' => 'closed'] + MR, ['state' => 'locked'] + MR, ['draft' => true] + MR, ['draft' => true, 'state' => 'merged'] + MR, ['author' => null] + MR])]);

// getReview.
$add('getReview', [REF, 7], [json(MR)]);
foreach ([['merge_status' => 'cannot_be_merged'], ['merge_status' => null], ['description' => null], ['description' => '']] as $change) {
    $add('getReview', [REF, 7], [json($change + MR)]);
}
foreach ([0, -1] as $number) {
    $add('getReview', [REF, $number], []);
}

// createReview.
foreach ([
    ['title' => 'T', 'sourceBranch' => 'f', 'targetBranch' => 'main'],
    ['title' => 'T', 'sourceBranch' => 'f', 'targetBranch' => 'main', 'body' => 'B'],
    ['title' => 'T', 'sourceBranch' => 'f', 'targetBranch' => 'main', 'body' => ''],
    ['title' => 'T', 'sourceBranch' => 'f', 'targetBranch' => 'main', 'body' => null],
    ['title' => 'T', 'sourceBranch' => 'f', 'targetBranch' => 'main', 'draft' => true],
    ['title' => 'ü "q" /', 'sourceBranch' => 'feat/x', 'targetBranch' => 'main'],
    ['title' => ' ', 'sourceBranch' => 'f', 'targetBranch' => 'main'],
    ['title' => 'T', 'sourceBranch' => '', 'targetBranch' => 'main'],
    ['title' => 'T', 'sourceBranch' => 'f', 'targetBranch' => "\n"],
    ['sourceBranch' => 'f', 'targetBranch' => 'main'],
    ['title' => 5, 'sourceBranch' => 'f', 'targetBranch' => 'main'],
] as $input) {
    $add('createReview', [REF, $input], [json(MR, 201)]);
}

foreach (['Draft: T', 'draft: T', 'DRAFT:T', '[Draft] T', '(draft) T', "  Draft: T", "\t[DRAFT]T", "\xC2\xA0Draft: T", 'Drafting T', 'Draft T', 'T draft:', 'WIP: T', "T\nDraft: x", 'ü'] as $title) {
    $add('createReview', [REF, ['title' => $title, 'sourceBranch' => 'f', 'targetBranch' => 'main', 'draft' => true]], [json(MR, 201)]);
}
foreach ([false, null, 1, 'true', []] as $draft) {
    $add('createReview', [REF, ['title' => 'T', 'sourceBranch' => 'f', 'targetBranch' => 'main', 'draft' => $draft]], [json(MR, 201)]);
}
$add('createReview', [REF, ['title' => ' ', 'sourceBranch' => 'f', 'targetBranch' => 'main', 'draft' => true]], [json(MR, 201)]);

// compare.
$add('compare', [REF, 'main', 'feature/x'], [json(['commit' => ['id' => 'b2'], 'commits' => [COMMIT], 'diffs' => []])]);
$add('compare', [REF, 'a b', 'c&d=e'], [json(['commits' => []])]);
$add('compare', [REF, 'main', 'feature'], [json(['commit' => null])]);
$add('compare', [REF, 'main', 'feature'], [json(['commits' => [['parent_ids' => null] + COMMIT, array_diff_key(COMMIT, ['parent_ids' => 1])]])]);
foreach ([['', 'x'], ['x', ' '], ["\t", 'x']] as [$from, $to]) {
    $add('compare', [REF, $from, $to], []);
}

// checks, which walks every page.
$add('checks', [REF, 'a1b2c3d'], [json([pipeline(201, 'success'), pipeline(202, 'running')])]);
foreach (['created', 'pending', 'waiting_for_resource', 'preparing', 'running', 'success', 'canceled', 'skipped', 'failed', 'manual', 'scheduled'] as $status) {
    $add('checks', [REF, 'abc'], [json([pipeline(300, $status)])]);
}
$bare = pipeline(301, 'success');
unset($bare['web_url'], $bare['created_at'], $bare['updated_at']);
$add('checks', [REF, 'abc'], [json([$bare])]);
$add('checks', [REF, 'feat/x y'], [json([])]);
$add('checks', [REF, ' '], []);
$add('checks', [REF, 'abc'], [json([pipeline(1, 'success')], 200, ['X-Next-Page' => '2']), json([pipeline(2, 'failed')], 200, ['X-Next-Page' => '3']), json([pipeline(3, 'running')])]);
$pages = [];
for ($i = 1; $i <= 10; $i++) {
    $pages[] = json([pipeline($i, 'success')], 200, ['X-Next-Page' => (string) ($i + 1)]);
}
$add('checks', [REF, 'abc'], $pages);
$api = 'https://gitlab.com/api/v4/projects/group%2Fteam%2Fapp/pipelines';
$links = [
    "<$api?cursor=abc&per_page=100>; rel=\"next\"", '<https://evil.example/api/v4/projects/x/pipelines>; rel="next"', '<http://gitlab.com/api/v4/x>; rel="next"',
    '<https://gitlab.com:444/api/v4/x>; rel="next"', '<https://u:p@gitlab.com/api/v4/x>; rel="next"', '<https://gitlab.com/api/v4/x#f>; rel="next"', '<https://gitlab.com/api/v4/../x>; rel="next"',
    '<https://gitlab.com/api/v4/x/%2e%2e/y>; rel="next"', '<https://gitlab.com/api/v5/x>; rel="next"', '<https://GITLAB.COM:443/api/v4/x>; rel="next"', "<$api>; rel=\"prev\"",
    "<$api>; rel=next", "<$api>; REL=\"Next\"", "<$api?a=1,b=2>; rel=\"next\"", "<$api> ; rel=\"next\"", "<$api>x; rel=\"next\", <$api?page=9>; rel=\"next\"", "<$api>; rel=\"first next\"",
    "<$api>; title=\"x\"; rel=\"next\"", '<https://gitlab.com/api/v4/x y>; rel="next"', '<https://gitlab.com\\@evil/api/v4/x>; rel="next"', "<$api>; rel=",
];
foreach ($links as $link) {
    $add('checks', [REF, 'abc'], [json([pipeline(1, 'success')], 200, ['Link' => $link]), json([pipeline(2, 'failed')])]);
}
$add('checks', [REF, 'abc'], [json([pipeline(1, 'success')], 200, ['Link' => str_repeat('a', 8193)])]);
$add('checks', [REF, 'abc'], [json(['not' => 'a list'])]);

// Failures.
foreach ([400, 401, 403, 404, 405, 409, 410, 418, 422, 451] as $status) {
    $add('repository', [REF], [json(['message' => 'nope'], $status)]);
}
$bodies = [
    ['message' => ['title' => ["can't be blank", 'is too short'], 'base' => 'bad']], ['message' => ['a', 'b', 'a']], ['message' => ['0' => 'x', 'f' => [1, true, null, 2.5]]],
    ['error' => 'invalid_token', 'error_description' => 'Token expired'], ['error' => 'insufficient_scope'], ['message' => 5], [], ['message' => "multi\nline\x01"],
    ['message' => str_repeat('a', 501)], ['message' => str_repeat('a', 499).'€'], ['message' => 'echo '.TOKEN], ['message' => ['f' => ['x' => 'nested']]],
];
foreach ($bodies as $body) {
    $add('repository', [REF], [json($body, 422)]);
}
$deep = 'x';
for ($i = 0; $i < 40; $i++) {
    $deep = [$deep];
}
$add('repository', [REF], [json(['message' => 'deep', 'nest' => $deep], 400)]);
$add('repository', [REF], [raw(404, 'not json')]);
$add('repository', [REF], [raw(404, '')]);
$add('repository', [REF], [raw(404, '"just a string"')]);
foreach (['', '30', ' 30 ', 'abc', 'Wed, 21 Oct 2015 07:28:00 GMT', '-1', '1.5'] as $after) {
    $add('repository', [REF], [json(['message' => 'slow'], 429, $after === '' ? [] : ['Retry-After' => $after])]);
}
foreach ([500, 502, 503, 599] as $status) {
    $add('repository', [REF], [json(['message' => 'down'], $status), json(PROJECT)]);
    $add('repository', [REF], [json([], $status), json([], $status), json([], $status), json(PROJECT)]);
    $add('createReview', [REF, ['title' => 'T', 'sourceBranch' => 'f', 'targetBranch' => 'main']], [json([], $status), json(MR, 201)]);
}
foreach ([301, 302, 303, 304, 307, 308] as $status) {
    $add('repository', [REF], [raw($status, '', ['Location' => 'https://evil.example/'])]);
}
$add('repository', [REF], [['connect' => 'cURL error 7: Failed to connect']]);
$add('createReview', [REF, ['title' => 'T', 'sourceBranch' => 'f', 'targetBranch' => 'main']], [['connect' => 'reset']]);
$add('repository', [REF], [raw(200, '<html>sign in</html>', ['Content-Type' => 'text/html'])]);
$add('repository', [REF], [raw(200, 'nope')]);
$add('repository', [REF], [raw(200, '')]);
$add('repository', [REF], [raw(200, "  \n")]);
$add('repository', [REF], [raw(200, '42')]);
$add('repository', [REF], [raw(200, '"text"')]);
$add('repository', [REF], [raw(200, 'null')]);

$rows = array_map('run', $cases);

$baseUrls = [];
foreach ([
    'https://gitlab.com', 'https://gitlab.com/', 'https://GitLab.Example.COM', 'https://gitlab.com:443', 'https://gitlab.com:8443', 'https://gitlab.com:0', 'https://example.com/gitlab',
    'https://example.com/gitlab/', 'https://example.com/a/b/c', 'https://example.com/api/v4', 'https://example.com/gitlab/API/V3', 'https://example.com/api/v4x', 'https://example.com/%2e%2e',
    'https://example.com/a/../b', 'https://example.com/./a', 'https://example.com//a', 'https://example.com/a b', 'https://example.com/ü', 'http://gitlab.com', 'HTTPS://gitlab.com', 'ftp://gitlab.com',
    'gitlab.com', '//gitlab.com', 'https://', 'https://u:p@gitlab.com', 'https://u@gitlab.com', 'https://gitlab.com?x=1', 'https://gitlab.com#x', 'https://gitlab.com/?', 'https://gitlab.com\\@evil.example',
    "https://gitlab.com\n", "https://gitlab.com\t", '', ' ', 'https://[::1]', 'https://[::1]:8443/gitlab', 'https://[zz]', 'https://127.0.0.1', 'https://-bad.example', 'https://bad-.example', 'https://a..b',
    'https://a_b.example', 'https://ex ample.com', 'https://xn--bcher-kva.example', 'https://gitlab.com:99999', 'https://gitlab.com:abc', 'https://gitlab.com/~user', 'https://gitlab.com/a.b-c_d~e',
] as $url) {
    try {
        $baseUrls[] = ['url' => $url, 'result' => GitLabClient::normalizeBaseUrl($url)];
    } catch (Throwable $e) {
        $baseUrls[] = ['url' => $url, 'error' => failure($e)];
    }
}

$projectPaths = [];
foreach ([['group', 'app'], ['group/sub', 'app'], ['a b', 'c'], ['ü', 'ß'], ['~', '.'], ['', 'x'], ['x', ''], [' ', 'x'], ['%', '#'], ['..', '..'], ["\t", 'x'], ['a+b', 'c=d']] as [$owner, $name]) {
    try {
        $projectPaths[] = ['owner' => $owner, 'name' => $name, 'result' => GitLabClient::projectPath($owner, $name)];
    } catch (Throwable $e) {
        $projectPaths[] = ['owner' => $owner, 'name' => $name, 'error' => failure($e)];
    }
}

$commit = trim((string) shell_exec('git -C '.escapeshellarg($source).' rev-parse HEAD'));
$out = ['_source' => $commit, '_fancyGit' => \Composer\InstalledVersions::getPrettyVersion('particle-academy/fancy-git'), 'token' => TOKEN, 'rows' => $rows, 'baseUrls' => $baseUrls, 'projectPaths' => $projectPaths];
file_put_contents(__DIR__.'/../tests/fixtures/php-reference.json', json_encode($out, JSON_THROW_ON_ERROR | JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE | JSON_PRESERVE_ZERO_FRACTION)."\n");
fwrite(STDOUT, count($rows).' rows, '.count($baseUrls).' base URLs, '.count($projectPaths)." project paths\n");
