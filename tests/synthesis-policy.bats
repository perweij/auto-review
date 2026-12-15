#!/usr/bin/env bats
# shellcheck disable=SC2030,SC2031
load helpers/fixture

assert_focused_independent_reviews() {
    local saved=$1
    jq -e 'all(.phases["reviewer-1"],.phases["reviewer-2"]; .testing_policy=="focused")' "$saved/manifest.json"
    jq -e --rawfile policy "$PROJECT_ROOT/prompts/independent.txt" '
        [.[]|select(.stage=="reviewer-1")][-1].argv as $claude |
        [.[]|select(.stage=="reviewer-2")][-1].argv as $codex |
        $claude[$claude|index("--append-system-prompt")+1] as $instructions |
        ($instructions|startswith($policy) and contains("git diff refs/pr-review/7/base...HEAD")) and
        ([$codex[]|select(startswith("developer_instructions="))|ltrimstr("developer_instructions=")|fromjson]==[$instructions+"\n"]) and
        $codex[1]=="exec" and $codex[2]!="review"' "$saved/logs/commands.json"
}

@test "focused policy reaches both independent reviewers and synthesis while resume reuses all stages" {
    run_review --claude-1-model haiku --codex-1-model gpt-6-luna --processing claude-1; assert_success
    saved=$(run_directory)
    manifest_is '.phases.synthesis.testing_policy=="focused"'
    assert_focused_independent_reviews "$saved"
    manifest_is '.phases["reviewer-1"].model=="haiku" and .phases["reviewer-2"].model=="gpt-6-luna"'
    jq -e --rawfile policy "$PROJECT_ROOT/prompts/synthesis-testing-focused.txt" '
        [.[]|select(.stage=="synthesis")][-1].argv as $args |
        $args[$args|index("--append-system-prompt")+1]==($policy|rtrimstr("\n"))' "$saved/logs/commands.json"
    run_review; assert_success
    [[ $output == *'Reusing completed synthesis'* ]]
    [ "$(stage_log)" = $'claude\ncodex\nsynthesis\ncontributions' ]
}

@test "full-suite opt-in changes synthesis only and preserves completed drafts through failure" {
    run_review --processing claude-1; assert_success
    previous=$(run_directory)
    printf 'Human wording worth preserving\n' > "$previous/publication/review-body.md"
    hashes=$(sha256sum "$previous/reviews/synthesis.json" "$previous/publication/review-body.md")
    export MOCK_FAIL_STAGE=synthesis
    run_review --synthesis-tests full; assert_failure
    candidate=$(run_directory)
    assert_focused_independent_reviews "$candidate"
    [ "$candidate" != "$previous" ]
    [ ! -L "$previous/.current-review" ]
    [ "$(sha256sum "$previous/reviews/synthesis.json" "$previous/publication/review-body.md")" = "$hashes" ]
    manifest_is '.phases.synthesis.testing_policy=="full" and .phases.synthesis.status=="failed"'
    jq -e --rawfile policy "$PROJECT_ROOT/prompts/synthesis-testing-full.txt" '
        [.[]|select(.stage=="synthesis")][-1].argv as $args |
        $args[$args|index("--append-system-prompt")+1]==($policy|rtrimstr("\n"))' "$candidate/logs/commands.json"
    unset MOCK_FAIL_STAGE
    run_review --synthesis-tests full; assert_success
    [ "$(realpath -e "$previous/.current-review")" = "$candidate" ]
    [ "$(sha256sum "$previous/reviews/synthesis.json" "$previous/publication/review-body.md")" = "$hashes" ]
    [ "$(stage_log)" = $'claude\ncodex\nsynthesis\ncontributions\nsynthesis\nsynthesis\ncontributions' ]
}

@test "Codex synthesis full-suite permission does not reach either independent reviewer" {
    run_review --processing codex-2 --synthesis-tests full; assert_success
    saved=$(run_directory)
    assert_focused_independent_reviews "$saved"
    manifest_is '.phases.synthesis.testing_policy=="full"'
    [[ $(cat "$FIXTURE/synthesis-stdin") == *'Synthesis verification policy: full'* ]]
    jq -e '[.[]|select(.stage=="synthesis")][-1].argv | .[0]=="codex" and index("--output-schema")!=null' "$saved/logs/commands.json"
}

@test "invalid synthesis policy is rejected before authentication or model calls" {
    run_review --synthesis-tests all
    assert_failure
    [[ $output == *'--synthesis-tests: invalid choice:'* && $output == *'focused, full'* || $output == *"'focused', 'full'"* ]]
    [ ! -e "$FIXTURE/calls.jsonl" ]
    run_review --synthesis-tests
    assert_failure
    [[ $output == *'expected one argument'* ]]
    [ ! -e "$FIXTURE/calls.jsonl" ]
}
