#!/usr/bin/env bats
# shellcheck disable=SC2030,SC2031
load helpers/fixture

@test "a stale GitHub pull ref can be replaced by the verified same-repository branch on resume" {
    run_review
    assert_success
    git commit -qm 'Updated feature' --allow-empty
    git push -q "$FIXTURE/remote.git" HEAD:refs/heads/feature
    # Leave the tracking ref behind to catch accidental updates by review.
    git update-ref refs/remotes/upstream/feature "$HEAD_SHA"
    MOCK_PR_HEAD_SHA=$(git rev-parse HEAD)
    export MOCK_PR_HEAD_SHA MOCK_PR_FORK=false
    run_review
    assert_success
    [[ $output == *'Retrying with the same-repository source branch refs/heads/feature'* ]]
    manifest_is ".snapshot.head == \"$MOCK_PR_HEAD_SHA\" and .snapshot_history[-1].snapshot.head == \"$HEAD_SHA\""
    [ "$(git rev-parse refs/pr-review/7/head)" = "$MOCK_PR_HEAD_SHA" ]
    [ "$(git --git-dir="$FIXTURE/remote.git" rev-parse refs/pull/7/head)" = "$HEAD_SHA" ]
    [ "$(git rev-parse refs/remotes/upstream/feature)" = "$HEAD_SHA" ]
}

@test "a stale pull ref cannot select a fork's namesake or an unverified source tip" {
    git push -q "$FIXTURE/remote.git" "$BASE:refs/heads/feature"
    export MOCK_PR_HEAD_SHA="$BASE"
    run_review
    assert_failure
    [[ $output == *'Could not establish a consistent snapshot'* ]]
    [[ $output != *'Retrying with the same-repository source branch'* ]]
    export MOCK_PR_FORK=false
    git commit -qm 'Unreported branch update' --allow-empty
    git push -q "$FIXTURE/remote.git" HEAD:refs/heads/feature
    run_review
    assert_failure
    [[ $output == *'Fetched refs/heads/feature at '* ]]
    [ ! -f "$FIXTURE/stages" ]
    [ ! -d "$FIXTURE/repo-review-pr-7" ]
}

@test "merged and closed PRs review the recorded base after main advances" {
    export MOCK_PR_BASE_SHA=$BASE
    git commit --allow-empty -qm 'Main after merge'
    git push -q "$FIXTURE/remote.git" HEAD:refs/heads/main
    for state in MERGED CLOSED; do
        export MOCK_PR_STATE=$state
        run_review; assert_success
        [[ $output != *'PR refs changed during setup'* ]]
        [ "$(git rev-parse refs/pr-review/7/base)" = "$BASE" ]
        [ "$(jq -r .snapshot.merge_base "$(run_directory)/manifest.json")" = "$BASE" ]
        [ -s "$(run_directory)/context/pr.diff" ]
        [ ! -f "$FIXTURE/post-count" ]
    done
}

@test "open PRs use the live base branch when PR metadata retains an older base" {
    export MOCK_PR_BASE_SHA=$BASE
    git commit --allow-empty -qm 'Main advanced after PR creation'
    git push -q "$FIXTURE/remote.git" HEAD:refs/heads/main
    run_review; assert_success
    [[ $output != *'PR refs changed during setup'* ]]
    [ "$(git rev-parse refs/pr-review/7/base)" = "$(git rev-parse HEAD)" ]
    [ "$(jq -r .snapshot.base "$(run_directory)/manifest.json")" = "$(git rev-parse HEAD)" ]
    [ ! -f "$FIXTURE/post-count" ]
}
