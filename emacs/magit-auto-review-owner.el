;;; magit-auto-review-owner.el --- PR owner toolkit -*- lexical-binding: t; -*-

;; SPDX-License-Identifier: GPL-3.0-or-later
;;; Commentary:
;; Independent owner buffers and commands over the shared backend API.
;; Verified staging prepares native Magit; commits and pushes stay interactive.
;;; Code:
(require 'magit-auto-review)
(require 'magit-commit)
(require 'transient)
(declare-function magit-auto-review-owner-settings-open "magit-auto-review-owner-settings" ())

(autoload 'magit-auto-review-environment-menu "magit-auto-review-actions" nil t)
(autoload 'magit-auto-review-environment-available-p "magit-auto-review-actions")
(defface magit-auto-review-owner-heading
  '((t :inherit magit-section-heading :weight bold))
  "Owner group headings; inherit the theme's Magit heading color."
  :group 'magit-auto-review)

(defface magit-auto-review-owner-subheading
  '((t :inherit default :weight bold))
  "Headings for subsections inside Owner groups."
  :group 'magit-auto-review)

(defface magit-auto-review-owner-attention
  '((t :inherit default :weight bold))
  "Owner items with work remaining, distinct from group headings."
  :group 'magit-auto-review)

(defface magit-auto-review-owner-item
  '((t :inherit shadow :weight normal))
  "Owner items without pending action, including handled and resolved feedback."
  :group 'magit-auto-review)

(defun magit-auto-review-owner--heading (text &optional face)
  "Insert a section heading with TEXT in FACE."
  (magit-insert-heading (propertize text 'font-lock-face (or face 'magit-auto-review-owner-heading))))

(defvar-local magit-auto-review-owner--view nil)
(defvar-local magit-auto-review-owner--process nil)
(defvar-local magit-auto-review-owner--operation nil)
(defvar-local magit-auto-review-owner--sections nil)
(defvar-local magit-auto-review-owner--retry nil)
(defvar-local magit-auto-review-owner--trust nil)
(defvar-local magit-auto-review-owner--trust-paths nil)
(defvar-local magit-auto-review-owner--trust-diff nil)
(defvar-local magit-auto-review-owner--editor-origin nil)
(defvar-local magit-auto-review-owner--editor-request nil)
(defvar-local magit-auto-review-owner--handoff nil)
(defvar-local magit-auto-review-owner--push-seen nil)

(defvar magit-auto-review-owner-mode-map
  (let ((map (make-sparse-keymap)))
    (set-keymap-parent map magit-section-mode-map)
    (dolist (binding '(("w" . magit-auto-review-owner-open-checkout) ("g" . magit-auto-review-owner-refresh)
                       ("G" . magit-auto-review-owner-fetch)
                       ("f" . magit-auto-review-owner-fix)
                       ("V" . magit-auto-review-owner-verify)
                       ("R" . magit-auto-review-owner-setup)
                       ("r" . magit-auto-review-owner-resume)
                       ("A" . magit-auto-review-owner-adopt)
                       ("p" . magit-auto-review-owner-replan)
                       ("k" . magit-auto-review-owner-defer)
                       ("U" . magit-auto-review-owner-restore)
                       ("i" . magit-auto-review-owner-acknowledge)
                       ("h" . magit-auto-review-owner-handled)
                       ("c" . magit-auto-review-owner-compose)
                       ("e" . magit-auto-review-owner-edit)
                       ("s" . magit-auto-review-owner-stage)
                       ("u" . magit-auto-review-owner-unstage)
                       ("d" . magit-auto-review-owner-diff)
                       ("m" . magit-auto-review-owner-magit)
                       ("a" . magit-auto-review-owner-associate)
                       ("P" . magit-auto-review-owner-publish)
                       ("O" . magit-auto-review-owner-recover)
                       ("x" . magit-auto-review-owner-resolve)
                       ("X" . magit-auto-review-owner-reopen)
                       ("K" . magit-auto-review-owner-cancel)
                       ("T" . magit-auto-review-owner-trust)
                       ("J" . magit-auto-review-owner-report-menu) ("E" . magit-auto-review-owner-report-menu)
                       ("L" . magit-auto-review-owner-log)
                       ("b" . magit-auto-review-owner-browse)
                       ("B" . magit-auto-review-pull-requests)
                       ("M" . magit-auto-review-select-toolkit)
                       ("?" . magit-auto-review-owner-menu)
                       ("q" . quit-window)))
      (define-key map (kbd (car binding)) (cdr binding)))
    map))

(define-derived-mode magit-auto-review-owner-mode magit-section-mode "PR Owner"
  "Inspect feedback and prepare owner fixes; F is reserved for later work."
  (setq-local buffer-read-only t)
  (setq-local truncate-lines nil)
  (add-hook 'window-buffer-change-functions #'magit-auto-review-owner--check-local-push nil t)
  (add-hook 'window-selection-change-functions #'magit-auto-review-owner--check-local-push nil t)
  (add-hook 'kill-buffer-query-functions #'magit-auto-review-owner--can-close nil t)
  (setq-local revert-buffer-function (lambda (&rest _) (magit-auto-review-owner-refresh)))
  (magit-auto-review-owner--render))

(defun magit-auto-review-owner--can-close ()
  "Keep an active owner's controls available until its operation stops."
  (if (process-live-p magit-auto-review-owner--process)
      (progn (message "Owner operation running; use K to cancel before killing this buffer") nil)
    t))

(defun magit-auto-review-owner--request (command &rest fields)
  "Build an owner COMMAND with FIELDS and the displayed revision."
  (when (member command '("owner-fix" "owner-prepare-commit" "owner-associate"))
    (magit-auto-review-owner--require-fixing))
  (append (magit-auto-review--identity) `((command . ,command)
            (session . ,(alist-get 'session magit-auto-review-owner--view))
            (revision . ,(alist-get 'revision magit-auto-review-owner--view))) fields))

(defun magit-auto-review-owner--fixing-p ()
  "Whether fixing is available in the saved Owner view."
  (or (not (magit-auto-review--gitlab-p))
      (magit-auto-review--true-p (alist-get 'available (alist-get 'fixing magit-auto-review-owner--view)))))

(defun magit-auto-review-owner--require-fixing ()
  "Reject fixing locally when the cached MR cannot support it."
  (unless (magit-auto-review-owner--fixing-p)
    (user-error "%s" (or (alist-get 'reason (alist-get 'fixing magit-auto-review-owner--view))
                          "Refresh GitLab to check fixing availability"))))

(defun magit-auto-review-owner--at (type)
  "Return the nearest containing section of TYPE."
  (let ((section (magit-current-section)))
    (while (and section (not (eq (oref section type) type)))
      (setq section (oref section parent)))
    section))

(defun magit-auto-review-owner--selected (type)
  "Select TYPE at point, a containing group, or sibling headings."
  (let* ((section (magit-current-section))
         (single (and (not (use-region-p)) (magit-auto-review-owner--at type)))
         (start (if (use-region-p) (region-beginning) (and section (oref section start))))
         (end (if (use-region-p) (region-end) (and section (oref section end))))
         (entries (cl-remove-if-not
                   (lambda (s) (and (eq (oref s type) type) start end
                                     (>= (oref s start) start) (< (oref s start) end)))
                   (reverse magit-auto-review-owner--sections))))
    (when (and (use-region-p)
               (or (not entries)
                   (> (length (delete-dups (mapcar (lambda (s) (oref s parent)) entries))) 1)
                   (not (= start (oref (car entries) start)))))
      (user-error "Select sibling headings, starting at the first heading"))
    (let ((ids (if single (list (oref single value))
                 (mapcar (lambda (s) (oref s value)) entries))))
      (unless ids (user-error "Choose an item or its group"))
      ids)))

(defun magit-auto-review-owner--feedback (key)
  "Return feedback KEY from the displayed snapshot."
  (cl-find key (alist-get 'feedback magit-auto-review-owner--view)
           :key (lambda (i) (alist-get 'key i)) :test #'equal))

(defun magit-auto-review-owner--reply (id)
  "Return outgoing reply ID."
  (cl-find id (alist-get 'replies magit-auto-review-owner--view)
           :key (lambda (i) (alist-get 'id i)) :test #'equal))

(defun magit-auto-review-owner--linked-commits (batch &optional key)
  "Return distinct commits associated with BATCH, optionally for feedback KEY."
  (delete-dups
   (cl-loop for association in (alist-get 'associations batch)
            when (or (not key) (equal key (format "%s" (car association))))
            append (copy-sequence (alist-get 'commits (cdr association))))))

(defun magit-auto-review-owner--commit-label (commits)
  "Describe saved COMMITS compactly without claiming publication or resolution."
  (if commits
      (concat " · Linked " (string-join (mapcar (lambda (sha) (substring sha 0 (min 12 (length sha)))) commits) ", "))
    ""))

(defun magit-auto-review-owner--batch-commit-label (batch &optional key)
  "Show a locally confirmed commit for BATCH, or its saved associations."
  (let* ((progress (alist-get 'commit_progress batch))
         (commits (and key (cdr (cl-find key (alist-get 'items progress)
                                        :key (lambda (entry) (format "%s" (car entry))) :test #'equal))))
         (commit (and (or (not key) (member key (magit-auto-review-owner--verified-keys batch)))
                      (alist-get 'commit (alist-get 'commit_match batch)))))
    (cond
     (commits (concat " · Committed " (string-join (mapcar (lambda (sha) (substring sha 0 (min 12 (length sha)))) commits) ", ")))
     ((and (not key) (> (or (alist-get 'total progress) 0) 1))
      (format " · Fixes committed %d/%d" (alist-get 'completed progress) (alist-get 'total progress)))
     (commit (concat " · Committed " (substring commit 0 (min 12 (length commit)))))
     (t (magit-auto-review-owner--commit-label (magit-auto-review-owner--linked-commits batch key))))))

(defun magit-auto-review-owner--commit-unit-at-point ()
  "Return the logical fix commit row at point."
  (when-let ((section (magit-auto-review-owner--at 'owner-commit-unit)))
    (cl-find (cdr (oref section value))
             (alist-get 'units (alist-get 'commit_plan (magit-auto-review-owner--batch-at-point)))
             :key (lambda (unit) (alist-get 'id unit)) :test #'equal)))

(defun magit-auto-review-owner--brief (text &optional width)
  "Return TEXT on one line, limited to WIDTH display columns."
  (truncate-string-to-width (string-join (split-string (or text "") "[\n\r\t ]+" t) " ")
                            (or width 100) nil nil "…"))

(defun magit-auto-review-owner--item-label (key)
  "Return a human-readable label for feedback KEY."
  (let ((item (magit-auto-review-owner--feedback key)))
    (magit-auto-review-owner--brief
     (or (alist-get 'title item) (magit-auto-review-owner--comment-body (car (alist-get 'comments item))) "Review feedback"))))

(defun magit-auto-review-owner--comment-body (comment)
  "Return COMMENT's display text, retaining compatibility with older backends."
  (or (alist-get 'display_body comment) (alist-get 'body comment) ""))

(defun magit-auto-review-owner--batch-at-point ()
  "Return the selected fix or the latest fix containing feedback at point."
  (unless (use-region-p)
    (let ((batch (magit-auto-review-owner--at 'owner-batch))
          (phase (magit-auto-review-owner--at 'owner-progress))
          (feedback (magit-auto-review-owner--at 'owner-feedback)))
      (if (or batch phase)
          (cl-find (if batch (oref batch value) (car (oref phase value))) (alist-get 'batches magit-auto-review-owner--view) :key (lambda (b) (alist-get 'id b)) :test #'equal)
        (when feedback
          (cl-find-if (lambda (b) (member (oref feedback value) (alist-get 'items b)))
                      (reverse (alist-get 'batches magit-auto-review-owner--view))))))))

(defun magit-auto-review-owner--batch-handled-p (batch)
  "Whether every feedback item in BATCH is explicitly handled locally."
  (and (alist-get 'items batch)
       (cl-every (lambda (key) (equal (alist-get 'triage (magit-auto-review-owner--feedback key)) "handled"))
                 (alist-get 'items batch))))

(defun magit-auto-review-owner--batch-history-p (batch)
  "Whether BATCH is a finished result belonging under History."
  (or (alist-get 'superseded_by batch)
      (and (equal (alist-get 'status batch) "ready")
           (not (magit-auto-review-owner--auto-pending-p batch))
           (magit-auto-review-owner--batch-handled-p batch))))

(defun magit-auto-review-owner--batch-resolved-p (batch)
  "Whether every item in BATCH has confirmed GitHub completion."
  (and (alist-get 'items batch)
       (cl-every (lambda (key) (let ((item (magit-auto-review-owner--feedback key)))
                                (or (alist-get 'remote_completion item) (alist-get 'github_completion item))))
                 (alist-get 'items batch))))

(defun magit-auto-review-owner--auto-pending-p (batch)
  "Whether BATCH still has automatic completion work or a stop to inspect."
  (and (equal (alist-get 'status batch) "ready")
       (magit-auto-review--true-p (alist-get 'auto_commit batch))
       (not (equal (alist-get 'status (alist-get 'commit_execution batch)) "complete"))))

(defun magit-auto-review-owner--auto-summary (batch)
  "Summarize automatic commits and outgoing replies for BATCH."
  (let* ((phase (alist-get 'commit_execution batch))
         (progress (alist-get 'commit_progress batch))
         (replies (cl-remove-if-not (lambda (reply) (and (equal (alist-get 'batch reply) (alist-get 'id batch))
                                                        (equal (alist-get 'status reply) "staged")))
                                    (alist-get 'replies magit-auto-review-owner--view))))
    (format "Fix verified · %s · %d/%d fixes committed · %d replies staged%s%s"
            (if (equal (alist-get 'status phase) "complete") "automatic commits complete"
              (concat "automatic completion " (or (alist-get 'status phase) "pending"))) (or (alist-get 'completed progress) 0)
            (or (alist-get 'total progress) 0) (length replies)
            (if (cl-some (lambda (reply) (magit-auto-review--true-p (alist-get 'awaiting_push reply))) replies) " (awaiting push)" "")
            (if (alist-get 'error phase) (concat " · " (alist-get 'error phase)) ""))))

(defun magit-auto-review-owner--verified-keys (batch)
  "Return BATCH's verified feedback, retaining compatibility with older saves."
  (if (assq 'verified_items batch) (alist-get 'verified_items batch) (alist-get 'items batch)))

(defun magit-auto-review-owner--final-verification-incomplete-p (batch)
  "Whether task work finished but BATCH lacks complete final verification."
  (let ((review (alist-get 'review batch))
        (tasks (alist-get 'tasks batch)))
    (and (member (alist-get 'status batch) '("paused" "needs_attention" "interrupted"))
         tasks
         (cl-every (lambda (task) (member (alist-get 'status task) '("complete" "skipped"))) tasks)
         (listp review)
         (or (equal (alist-get 'assessment review) "incomplete")
             (eq (alist-get 'complete review) :false)))))

(defun magit-auto-review-owner--batch-label (batch)
  "Describe BATCH's user-facing state without changing its saved status."
  (cond ((alist-get 'superseded_by batch) "Superseded")
        ((magit-auto-review-owner--batch-history-p batch)
         (if (magit-auto-review-owner--batch-resolved-p batch) "Resolved" "Done locally"))
        ((magit-auto-review--true-p (alist-get 'discussion_stale batch)) "Feedback changed")
        ((and (equal (alist-get 'status batch) "ready")
              (equal (alist-get 'total (alist-get 'commit_progress batch)) 0))
         "Verified · No commit needed")
        ((equal (alist-get 'status batch) "ready") "Verified")
        ((magit-auto-review-owner--final-verification-incomplete-p batch) "Verification incomplete")
        ((member (alist-get 'status batch) '("paused" "needs_attention" "interrupted")) "Needs attention")
        (t (capitalize (or (alist-get 'status batch) "Pending")))))

(defun magit-auto-review-owner--pause-reason (batch)
  "Return the current blocking explanation for BATCH."
  (let* ((pending (cl-find-if (lambda (task) (not (member (alist-get 'status task) '("complete" "skipped" "blocked"))))
                               (alist-get 'tasks batch)))
         (report (or (alist-get 'review pending) (alist-get 'implementation pending) (alist-get 'review batch))))
    (or (alist-get 'error batch)
        (and (alist-get 'blocking report)
             (string-join (append (when-let ((reason (alist-get 'repair_stop_reason pending))) (list reason))
                                  (alist-get 'blocking report)) " · "))
        (alist-get 'summary report)
        "Combined verification has not passed.")))

(defun magit-auto-review-owner--fix-conclusion (batch)
  "Describe BATCH's workflow result separately from process completion."
  (cond
   ((alist-get 'superseded_by batch) "Unused batch superseded by newer verified fixes; no action needed.")
   ((equal (alist-get 'status batch) "ready")
      (if (magit-auto-review--true-p (alist-get 'auto_commit batch))
          (if (magit-auto-review-owner--auto-pending-p batch)
              (magit-auto-review-owner--next-step batch)
            (concat (magit-auto-review-owner--auto-summary batch) " · " (magit-auto-review-owner--next-step batch)))
        (format "Fix verified · %d feedback item(s) · %s" (length (magit-auto-review-owner--verified-keys batch))
                (magit-auto-review-owner--next-step batch))))
   (t (format "Fix %s · %d/%d tasks complete · %s"
            (or (alist-get 'status batch) "stopped")
            (cl-count "complete" (alist-get 'tasks batch) :key (lambda (task) (alist-get 'status task)) :test #'equal)
            (length (alist-get 'tasks batch)) (magit-auto-review-owner--pause-reason batch)))))

(defun magit-auto-review-owner--push-visible-p (view)
  "Does a PR tracking ref contain the commits awaiting push in VIEW?"
  (let* ((target (alist-get 'push_target view))
         (branch (alist-get 'branch target))
         (worktree (alist-get 'worktree view))
         (waiting (seq-filter (lambda (r) (and (equal (alist-get 'status r) "staged")
                                               (magit-auto-review--true-p (alist-get 'awaiting_push r))))
                              (alist-get 'replies view))))
    (when (and waiting branch worktree (file-directory-p worktree)
               (cl-every (lambda (r) (alist-get 'commits r)) waiting))
      (let ((default-directory (file-name-as-directory worktree))
            (commits (delete-dups (mapcan (lambda (r) (copy-sequence (alist-get 'commits r))) waiting))))
        (seq-some (lambda (remote)
                    (let ((ref (concat "refs/remotes/" remote "/" branch)))
                      (cl-every (lambda (sha) (magit-rev-ancestor-p sha ref)) commits)))
                  (alist-get 'remotes target))))))

(defun magit-auto-review-owner--check-local-push (window)
  "Update the next action when WINDOW returns to Owner after a push."
  (with-current-buffer (window-buffer window)
    (let ((seen (magit-auto-review-owner--push-visible-p magit-auto-review-owner--view)))
      (unless (eq seen magit-auto-review-owner--push-seen)
        (setq magit-auto-review-owner--push-seen seen)
        (magit-auto-review-owner--render)))))

(defun magit-auto-review-owner--push-step ()
  "Describe the next action for staged replies awaiting forge confirmation."
  (if magit-auto-review-owner--push-seen
      "Next: G checks the push."
    "Next: C-u m opens Magit to push the complete series. Staged replies await the push."))

(defun magit-auto-review-owner--next-step (batch)
  "Explain the next useful action for BATCH using saved state only."
  (let* ((keys (magit-auto-review-owner--verified-keys batch))
         (items (mapcar #'magit-auto-review-owner--feedback keys))
         (outcomes (alist-get 'outcomes (alist-get 'review batch)))
         (fixed (if outcomes
                    (mapcar (lambda (o) (alist-get 'item o))
                            (cl-remove-if-not (lambda (o) (equal (alist-get 'status o) "fixed")) outcomes))
                  keys))
         (linked (cl-every (lambda (key) (magit-auto-review-owner--linked-commits batch key)) fixed))
         (replies (cl-remove-if-not (lambda (r) (and (member (alist-get 'source r) keys)
                                                    (equal (alist-get 'batch r) (alist-get 'id batch))))
                                    (alist-get 'replies magit-auto-review-owner--view))))
    (cond
     ((alist-get 'superseded_by batch)
      "The same feedback was verified by newer fixes. No resume is needed; this unused batch is retained for inspection.")
     ((cl-some (lambda (r) (and (equal (alist-get 'status r) "staged")
                                (magit-auto-review--true-p (alist-get 'awaiting_push r)))) replies)
      (magit-auto-review-owner--push-step))
     ((magit-auto-review-owner--batch-history-p batch)
      (if (magit-auto-review-owner--batch-resolved-p batch)
          "Finished: replies published and threads resolved. Saved reports and commit links remain available below."
        "Finished locally. Pushing commits and publishing remote replies are separate actions; saved reports and commit links remain below."))
     ((magit-auto-review--true-p (alist-get 'discussion_stale batch)) "Next: inspect the changed feedback, then p replans unfinished work.")
     ((member (alist-get 'status batch) '("running" "planning" "reviewing"))
      (if (magit-auto-review--true-p (alist-get 'auto_commit batch))
          "The round is running. g reloads progress. Automatic commits and replies follow final verification."
        "The round is running. g reloads progress."))
     ((and (not (equal (alist-get 'status batch) "ready"))
           (not (alist-get 'attempts batch)) (not (alist-get 'plans batch)) (not (alist-get 'tasks batch)))
      "No model work has started. R changes provider/model/effort; r resumes with those settings. T applies only to agent-configuration trust requests.")
     ((alist-get 'formatter_error batch)
      (concat (alist-get 'formatter_error batch)
              (if (or (magit-auto-review--true-p (alist-get 'combined_repair_pending batch))
                      (cl-some (lambda (task) (member (alist-get 'status task) '("fixing" "repairing")))
                               (alist-get 'tasks batch)))
                  "\nCorrect the reported blocker, inspect the retained fix with d, then A adopts it for verification."
                "\nCorrect the reported blocker. A adopts manual edits; r retries verification after a tool setup change.")))
     ((magit-auto-review--true-p (alist-get 'can_retry_final_recovery batch))
      "Final recovery stopped. Address the blocker described below, then r retries final recovery and keeps all completed tasks.")
     ((alist-get 'recovery_stop batch) "Next: inspect the recovery diagnosis below. Address the blocker before replanning with p.")
     ((magit-auto-review-owner--final-verification-incomplete-p batch)
      "Task work is complete; final verification is incomplete. Inspect the full blocking reason below and fix its prerequisites, then r resumes verification. Automatic commits and replies wait for final verification; m inspects the worktree.")
     ((cl-some (lambda (task) (and (equal (alist-get 'status task) "needs_attention")
                                      (alist-get 'repair_stop_reason task)))
               (alist-get 'tasks batch))
      "Next: d inspects the blockers. A adopts manual corrections, or p replans unfinished work.")
     ((not (equal (alist-get 'status batch) "ready")) "Next: inspect with d; r resumes, or A adopts manual edits. m opens status only until verification succeeds.")
     ((magit-auto-review-owner--auto-pending-p batch)
      (concat (magit-auto-review-owner--auto-summary batch) "\n"
              (if (magit-auto-review--true-p (alist-get 'inspection_required (alist-get 'commit_execution batch)))
                  "Next: inspect retained commits and changes in Magit; automatic completion requires manual reconciliation."
                "Next: r retries unfinished automatic completion; C-u r selects automatic or manual completion.")))
     ((not keys) "No verified feedback to finish. Inspect the task details and remaining feedback.")
     ((cl-every (lambda (item) (equal (alist-get 'triage item) "handled")) items)
      "Verified feedback is handled locally. Remaining feedback needs separate work; select it under Attention needed.")
     ((and outcomes (not fixed) (not replies))
      (if (cl-some (lambda (item) (and (equal (alist-get 'kind item) "thread")
                                       (magit-auto-review--true-p (alist-get 'can_reply item)))) items)
          "No commit needed. Select the thread and press c to draft a reply, s to stage it, then P to preview. x resolves the thread."
        "No new code fix is needed. h marks the verified feedback handled locally."))
     ((member (alist-get 'status (alist-get 'commit_progress batch)) '("diverged" "ambiguous"))
      (concat "Next: inspect in Magit. " (alist-get 'reason (alist-get 'commit_progress batch))))
     ((and (alist-get 'commit_progress batch)
           (< (alist-get 'completed (alist-get 'commit_progress batch)) (alist-get 'total (alist-get 'commit_progress batch))))
      (format "Next: m on this batch prepares commit %d of %d; commit with C-c C-c, then g checks it."
              (1+ (alist-get 'completed (alist-get 'commit_progress batch)))
              (alist-get 'total (alist-get 'commit_progress batch))))
     ((and (not linked) (alist-get 'commit_match batch))
      (if (cl-every (lambda (item) (equal (alist-get 'kind item) "local_review")) items)
          "Exact fix commit detected. g finishes verified local findings; explicitly restored findings stay queued until h or a new fix."
        "Exact fix commit detected. Next: inspect/push it in Magit, then a prepares replies for GitHub feedback."))
     ((not linked) "Next: m prepares or inspects the commit in Magit; after committing, g checks it here.")
     ((cl-every (lambda (item) (equal (alist-get 'kind item) "local_review")) items)
      "Next: h finishes this local feedback and removes it from Attention needed. No GitHub reply is needed.")
     ((cl-some (lambda (issue) (equal (alist-get 'kind issue) "awaiting_push")) (alist-get 'reply_issues batch))
      "Commit linked locally; push required before creating the remaining replies. Push with C-u m, then a creates staged replies; P previews publication.")
     ((alist-get 'reply_issues batch)
      (concat "Reply preparation needs inspection: "
              (string-join (mapcar (lambda (issue) (alist-get 'reason issue)) (alist-get 'reply_issues batch)) "; ")))
     ((cl-some (lambda (r) (equal (alist-get 'status r) "unstaged")) replies)
      "Next: inspect the unstaged replies under Replies, stage those you want with s, then P previews publication.")
     ((cl-some (lambda (r) (equal (alist-get 'status r) "staged")) replies)
      "Next: inspect the staged replies, then P previews publication. They are already staged; no s is needed.")
     ((not replies) "Commit linked locally. Push with C-u m, then a checks GitHub and creates staged replies; P previews publication.")
     ((magit-auto-review-owner--finishable-replies replies "published")
      "Replies published. P finishes the open threads together.")
     ((cl-some (lambda (item) (and (equal (alist-get 'kind item) "thread")
                                    (magit-auto-review--true-p (alist-get 'can_resolve item))
                                    (not (magit-auto-review--true-p (alist-get 'is_resolved item))))) items)
      "Replies published. Select each thread and press x to resolve it.")
     (t "Replies are published. h marks the feedback handled locally."))))

(defun magit-auto-review-owner-report ()
  "Open the selected batch's local execution report without running models."
  (interactive)
  (let* ((origin (current-buffer))
         (batch (magit-auto-review-owner--batch-id))
         (result (magit-auto-review--call
                  (magit-auto-review-owner--request "owner-report" `(batch . ,batch)))))
    (magit-auto-review-owner-refresh)
    (find-file (alist-get 'report_path result))
    (magit-auto-review--copy-identity origin)))

(defun magit-auto-review-owner-publish-report ()
  "Explicitly publish the selected stopped batch's execution snapshot."
  (interactive)
  (let* ((batch (magit-auto-review-owner--batch-id))
         (result (magit-auto-review--call
                  (magit-auto-review-owner--request "owner-publish-report" `(batch . ,batch)))))
    (magit-auto-review-owner-refresh)
    (message "Execution report: %s" (alist-get 'report_url result))))

(defun magit-auto-review-owner--report-batch ()
  (or (magit-auto-review-owner--batch-at-point)
      (car (last (alist-get 'batches magit-auto-review-owner--view)))))

(defun magit-auto-review-owner--report-label (batch)
  (magit-auto-review--report-label
   (alist-get 'execution_report batch)
   (if (magit-auto-review--true-p (alist-get 'verify_only batch)) "Owner verification" "Owner fix")))

(transient-define-prefix magit-auto-review-owner-report-menu ()
  "Execution reports for the selected fixing batch."
  [[:description (lambda () (magit-auto-review-owner--report-label (magit-auto-review-owner--report-batch)))
    ("o" "Open local report" magit-auto-review-owner-report)
    ("p" "Publish snapshot to PR" magit-auto-review-owner-publish-report)]])

(defun magit-auto-review-owner--insert-batch (batch)
  "Insert a concise result for BATCH with folded verification and history."
  (magit-insert-section section (owner-batch (alist-get 'id batch) t)
    (push section magit-auto-review-owner--sections)
    (magit-auto-review-owner--heading
      (format "%s · %s%s" (magit-auto-review-owner--batch-label batch)
              (if (= (length (alist-get 'items batch)) 1)
                  (magit-auto-review-owner--item-label (car (alist-get 'items batch)))
                (format "%d feedback items" (length (alist-get 'items batch))))
              (magit-auto-review-owner--batch-commit-label batch))
      (if (magit-auto-review-owner--batch-history-p batch)
          'magit-auto-review-owner-item 'magit-auto-review-owner-attention))
    (unless (alist-get 'superseded_by batch)
      (insert (if (magit-auto-review--true-p (alist-get 'auto_commit batch)) "Auto commit" "Manual commit") " · C-u r chooses completion mode\n"))
    (when (alist-get 'execution_report batch)
      (insert-text-button (magit-auto-review-owner--report-label batch)
                          'follow-link t
                          'action (lambda (_button)
                                    (find-file (alist-get 'report_path (alist-get 'execution_report batch)))))
      (insert " · E opens report actions"
              (if (alist-get 'report_url (alist-get 'execution_report batch)) " · Published snapshot" " · Local") "\n"))
    (insert (magit-auto-review-owner--next-step batch) "\n")
    (when (equal (alist-get 'status batch) "ready")
      (let* ((plan (alist-get 'commit_plan batch))
             (progress (alist-get 'commit_progress batch))
             (units (alist-get 'units plan)))
        (when (alist-get 'reason plan) (insert "Commit grouping: " (alist-get 'reason plan) "\n"))
        (when (> (length units) 1)
          (insert "Logical fix commits (in order):\n")
          (cl-loop for unit in units for position from 1 do
                   (let ((sha (cdr (cl-find (alist-get 'id unit) (alist-get 'units progress)
                                           :key (lambda (entry) (format "%s" (car entry))) :test #'equal))))
                     (magit-insert-section section (owner-commit-unit (cons (alist-get 'id batch) (alist-get 'id unit)) t)
                       (push section magit-auto-review-owner--sections)
                       (magit-auto-review-owner--heading
                         (format "%d/%d · %s · %s" position (length units)
                                 (cond (sha (concat "Committed " (substring sha 0 (min 12 (length sha)))))
                                       ((member (alist-get 'status progress) '("diverged" "ambiguous")) "Inspect commits")
                                       ((= position (1+ (or (alist-get 'completed progress) 0))) "Ready to commit")
                                       (t "After earlier commit"))
                                 (magit-auto-review-owner--brief
                                  (if (equal (alist-get 'kind unit) "integration_repair")
                                      "Integration repair"
                                    (string-join (mapcar #'magit-auto-review-owner--item-label (alist-get 'items unit)) "; "))))
                         (if sha 'magit-auto-review-owner-item 'magit-auto-review-owner-attention))
                       (insert "m prepares or inspects this commit; d shows its exact patch.\n")
                       (dolist (key (alist-get 'items unit))
                         (insert "  · " (magit-auto-review-owner--item-label key) "\n"))))))))
    (when (> (length (alist-get 'items batch)) 1)
      (insert "Included feedback:\n")
      (dolist (key (alist-get 'items batch))
        (insert "  · " (magit-auto-review-owner--item-label key)
                (if (member key (magit-auto-review-owner--verified-keys batch)) "" " (not verified)") "\n")))
    (unless (equal (alist-get 'status batch) "ready")
      (insert (magit-auto-review-owner--fix-conclusion batch) "\n"))
    (when (and (equal (alist-get 'status batch) "ready")
               (< (length (magit-auto-review-owner--verified-keys batch)) (length (alist-get 'items batch))))
      (insert (format "Verified %d of %d feedback items; h on this fix handles only the verified items.\n"
                      (length (magit-auto-review-owner--verified-keys batch)) (length (alist-get 'items batch)))))
    (when-let ((summary (alist-get 'summary (alist-get 'review batch))))
      (insert "Result: " summary "\n"))
    (when (alist-get 'error batch)
      (insert (if (alist-get 'superseded_by batch) "Original stop (historical): " "Last stop: ")
              (alist-get 'error batch) "\n"))
    (dolist (attempt (alist-get 'attempts (alist-get 'commit_execution batch)))
      (insert (format "Commit %s · %s%s · artifacts: %s\n" (alist-get 'unit attempt) (alist-get 'status attempt)
                      (if (alist-get 'commit attempt) (concat " · " (alist-get 'commit attempt)) "")
                      (alist-get 'artifacts attempt))))
    (magit-insert-section section (owner-details (cons (alist-get 'id batch) 'verification) t)
      (push section magit-auto-review-owner--sections)
      (magit-auto-review-owner--heading "Verification and task details" 'magit-auto-review-owner-subheading)
      (insert (format "Started: %s\nBaseline: %s\n" (alist-get 'created_at batch) (alist-get 'baseline batch)))
      (dolist (rejection (alist-get 'plan_rejections batch))
        (insert (format "Rejected plan (%s): %s\n" (alist-get 'at rejection) (alist-get 'error rejection))))
      (dolist (line (magit-auto-review-owner--settings-lines
                     (or (alist-get 'effective_settings batch) (alist-get 'settings batch)) t))
        (insert line "\n"))
      (if (alist-get 'environment_profile batch)
          (dolist (attempt (alist-get 'attempts batch))
            (dolist (entry (alist-get 'stages attempt))
              (when-let ((report (alist-get 'environment_report (cdr entry))))
                (insert (format "%s · " (car entry)))
                (insert-text-button "Environment report" 'follow-link t
                                    'action (lambda (_) (find-file report)))
                (insert "\n"))))
        (insert "Environment setup unconfigured\n"))
      (magit-auto-review-owner--insert-report (alist-get 'review batch))
      (dolist (association (alist-get 'associations batch))
        (insert (format "Commit association: %s → %s (%s)\n" (car association)
                        (string-join (alist-get 'commits (cdr association)) ", ") (alist-get 'method (cdr association)))))
      (dolist (task (alist-get 'tasks batch))
        (magit-insert-section section (owner-task (alist-get 'id task) t)
          (push section magit-auto-review-owner--sections)
          (magit-auto-review-owner--heading
            (format "%s · %s" (capitalize (alist-get 'status task))
                    (magit-auto-review-owner--brief
                     (string-join (mapcar #'magit-auto-review-owner--item-label (alist-get 'items task)) "; ")))
            (if (member (alist-get 'status task) '("complete" "skipped"))
                'magit-auto-review-owner-item 'magit-auto-review-owner-attention))
          (insert (format "Plan: %s\nFeedback: %s\nPrerequisites: %s\n"
                          (alist-get 'rationale task) (string-join (alist-get 'items task) ", ")
                          (string-join (alist-get 'depends_on task) ", ")))
          (dolist (expected (alist-get 'expected task))
            (insert (format "Expected for %s: %s\n" (alist-get 'item expected) (alist-get 'outcome expected))))
          (when (magit-auto-review--true-p (alist-get 'verification_superseded task))
            (insert "Earlier verification superseded; inspect the final combined review.\n"))
          (magit-auto-review-owner--insert-report (alist-get 'implementation task))
          (magit-auto-review-owner--insert-report (alist-get 'review task)))))
    (when (alist-get 'attempts batch)
      (magit-insert-section section (owner-details (cons (alist-get 'id batch) 'history) t)
        (push section magit-auto-review-owner--sections)
        (magit-auto-review-owner--heading (format "Attempt history (%d; includes earlier reports)" (length (alist-get 'attempts batch))) 'magit-auto-review-owner-subheading)
        (dolist (attempt (alist-get 'attempts batch))
          (magit-insert-section section (owner-attempt (alist-get 'path attempt) t)
            (push section magit-auto-review-owner--sections)
            (magit-auto-review-owner--heading (format "%s attempt · %s · %s" (alist-get 'role attempt)
                                         (alist-get 'status attempt) (alist-get 'started_at attempt))
              'magit-auto-review-owner-item)
            (insert (format "Artifacts: %s (L opens the event log)\n" (alist-get 'path attempt)))
            (when (alist-get 'error attempt) (insert (alist-get 'error attempt) "\n"))
            (magit-auto-review-owner--insert-report (alist-get 'result attempt))))))))

(defun magit-auto-review-owner--feedback-status (item batch)
  "Describe ITEM's latest fix result without confusing it with local triage."
  (let* ((key (alist-get 'key item))
         (outcome (cl-find key (alist-get 'outcomes (alist-get 'review batch))
                           :key (lambda (value) (alist-get 'item value)) :test #'equal)))
    (cond
     ((cl-find-if (lambda (r) (and (equal key (alist-get 'source r))
                                   (equal (alist-get 'fingerprint r) (alist-get 'fingerprint item))
                                   (equal "published" (alist-get 'status r))))
                  (alist-get 'replies magit-auto-review-owner--view))
      "Reply published")
     ((not batch)
      (unless (or (equal (alist-get 'triage item) "handled")
                  (magit-auto-review--true-p (alist-get 'is_resolved item)))
        "Not run"))
     ((magit-auto-review--true-p (alist-get 'discussion_stale batch)) "Feedback changed; recheck")
     ((alist-get 'superseded_by batch) "Previous fix superseded")
     ((equal (alist-get 'status batch) "ready")
      (if (member key (magit-auto-review-owner--verified-keys batch))
          (pcase (alist-get 'status outcome)
            ("fixed" "Fixed and verified")
            ("already_addressed" "Already addressed; verified")
            ("no_change" "No change needed; verified")
            (_ "Verified"))
        "Not verified"))
     ((member (alist-get 'status batch) '("needs_attention" "paused" "interrupted"))
      "Fix needs attention")
     (t (concat "Fix " (or (alist-get 'status batch) "pending"))))))

(defun magit-auto-review-owner--title (item)
  "Describe ITEM without changing its original wording."
  (let* ((comment (car (alist-get 'comments item)))
         (body (magit-auto-review-owner--comment-body comment))
         (line (car (split-string body "\n" t)))
         (batch (cl-find-if (lambda (b) (member (alist-get 'key item) (alist-get 'items b)))
                            (reverse (alist-get 'batches magit-auto-review-owner--view)))))
    (format "%s%s%s%s%s%s%s%s"
            (if (equal (alist-get 'kind item) "local_review") "Local review · " "")
            (cond ((magit-auto-review--true-p (alist-get 'is_resolved item)) "Resolved · ")
                  ((equal (alist-get 'triage item) "handled") "Handled · ") (t ""))
            (if (magit-auto-review--true-p (alist-get 'unread item)) "NEW · " "")
            (if (magit-auto-review--true-p (alist-get 'is_outdated item)) "Outdated · " "")
            (if (alist-get 'path item) (concat (alist-get 'path item) " · ") "")
            (truncate-string-to-width (or (alist-get 'title item) line (alist-get 'state item) (alist-get 'key item)) 110 nil nil "…")
            (let ((status (magit-auto-review-owner--feedback-status item batch)))
              (if status (concat " · " status) ""))
            (magit-auto-review-owner--batch-commit-label batch (alist-get 'key item)))))

(defun magit-auto-review-owner--insert-feedback (item)
  "Insert ITEM and its full saved conversation."
  (magit-insert-section section (owner-feedback (alist-get 'key item) t)
    (push section magit-auto-review-owner--sections)
    (magit-auto-review-owner--heading
     (magit-auto-review-owner--title item)
     (if (or (magit-auto-review--true-p (alist-get 'attention item))
             (magit-auto-review-owner--own-available-p item))
         'magit-auto-review-owner-attention 'magit-auto-review-owner-item))
    (when (equal (alist-get 'kind item) "thread")
      (insert (format "Thread: %s%s\n"
                      (if (magit-auto-review--true-p (alist-get 'is_resolved item)) "resolved" "unresolved")
                      (if (magit-auto-review--true-p (alist-get 'is_outdated item)) "; code context outdated" ""))))
    (when (equal (alist-get 'kind item) "review")
      (insert (format "Review verdict: %s%s\n" (alist-get 'state item)
                      (if (magit-auto-review--true-p (alist-get 'change_requested item)) " · outstanding change request" ""))))
    (when (equal (alist-get 'kind item) "local_review")
      (let* ((source (alist-get 'source item))
             (head (alist-get 'head (alist-get 'snapshot source))))
        (insert (format "Local review of %s · %s\n" head (string-join (alist-get 'finding_ids source) ", ")))
        (when (and (alist-get 'metadata magit-auto-review-owner--view)
                   (not (equal head (alist-get 'headRefOid (alist-get 'metadata magit-auto-review-owner--view)))))
          (insert "The PR head has changed since this review; fixes recheck the current code.\n"))
        (insert (format "No %s reply destination; commit associations remain local.\n" (magit-auto-review--forge-label)))
        (magit-auto-review--insert-code (alist-get 'review_context item))
        (dolist (evidence (alist-get 'evidence item)) (insert (format "Evidence: %s\n" evidence)))
        (dolist (comment (alist-get 'comments (alist-get 'thread (alist-get 'review_context item))))
          (insert (format "Saved discussion · %s\n%s\n\n" (alist-get 'author comment) (alist-get 'body comment))))))
    (when (alist-get 'diff_hunk item) (insert (alist-get 'diff_hunk item) "\n\n"))
    (dolist (comment (alist-get 'comments item))
      (insert (format "%s · %s\n%s\n\n" (alist-get 'author comment)
                      (or (alist-get 'url comment) "") (magit-auto-review-owner--comment-body comment))))))

(defun magit-auto-review-owner--own-available-p (item)
  "Whether ITEM is own-authored feedback available for explicit selection."
  (and (magit-auto-review--true-p (alist-get 'own_only item))
       (equal (alist-get 'triage item) "available")
       (not (magit-auto-review--true-p (alist-get 'is_resolved item)))
       (not (magit-auto-review--true-p (alist-get 'missing item)))))

(defun magit-auto-review-owner--finding-phase (batch key)
  "Describe progress on KEY across all its tasks in BATCH."
  (let* ((tasks (cl-remove-if-not (lambda (task) (member key (alist-get 'items task)))
                                  (alist-get 'tasks batch)))
         (states (mapcar (lambda (task) (alist-get 'status task)) tasks))
         (paused (member (alist-get 'status batch) '("paused" "needs_attention" "interrupted"))))
    (cond
     ((equal (alist-get 'status batch) "ready")
      (if (member key (magit-auto-review-owner--verified-keys batch)) "Verified" "Needs attention"))
     ((or (member "needs_attention" states) (member "blocked" states)) "Blocked")
     ((and states (cl-every (lambda (state) (equal state "skipped")) states)) "Skipped")
     ((and states (cl-every (lambda (state) (member state '("complete" "skipped"))) states))
      "Task checks passed")
     ((cl-intersection states '("reviewing" "fixing" "repairing" "running") :test #'equal)
      (if paused "Paused" "In progress"))
     ((and paused (null tasks)) "Paused")
     (t "Queued"))))

(defun magit-auto-review-owner--insert-round-progress (batch items)
  "Show each feedback item in ITEMS once under its current phase in BATCH."
  (let ((groups (seq-group-by (lambda (item)
                               (magit-auto-review-owner--finding-phase batch (alist-get 'key item)))
                             items)))
    (dolist (phase '("Blocked" "Needs attention" "Paused" "In progress" "Queued"
                     "Task checks passed" "Verified" "Skipped"))
      (when-let ((members (cdr (assoc phase groups))))
        (magit-insert-section section (owner-progress (cons (alist-get 'id batch) phase) t)
          (push section magit-auto-review-owner--sections)
          (magit-auto-review-owner--heading (format "%s (%d)" phase (length members)) 'magit-auto-review-owner-subheading)
          (mapc #'magit-auto-review-owner--insert-feedback members))))))

(defun magit-auto-review-owner--dashboard-step (view batch)
  "Choose the next available action from VIEW and its current BATCH."
  (let* ((replies (alist-get 'replies view))
         (staged (seq-filter (lambda (r) (equal (alist-get 'status r) "staged")) replies))
         (unstaged (seq-filter (lambda (r) (equal (alist-get 'status r) "unstaged")) replies))
         (open (magit-auto-review-owner--finishable-replies replies "published"))
         (feedback (alist-get 'feedback view)))
    (cond
     ((process-live-p magit-auto-review-owner--process)
      "Owner operation running. L opens the operation log; g reloads progress.")
     ((and (or staged unstaged open)
           (member (alist-get 'state (alist-get 'metadata view)) '("CLOSED" "MERGED")))
      "Publication requires an open change. G refreshes its forge status.")
     ((seq-some (lambda (a) (member (alist-get 'status a) '("submitting" "ambiguous"))) (alist-get 'actions view))
      "Next: O checks delivery receipts before you publish again.")
     ((seq-some (lambda (r) (magit-auto-review--true-p (alist-get 'awaiting_push r))) staged)
      (magit-auto-review-owner--push-step))
     ((seq-some (lambda (r) (alist-get 'needs_attention r)) staged)
      "Next: inspect the flagged staged reply and its feedback before publishing.")
     (staged (format "Next: P previews %d staged %s%s." (length staged)
                     (if (= (length staged) 1) "reply" "replies")
                     (if (magit-auto-review-owner--finishable-replies staged "staged")
                         "; choose publish and resolve to finish eligible threads" "")))
     (open (format "Next: P resolves open threads with published fix replies (%s)."
                   (magit-auto-review-owner--thread-list open)))
     ((seq-some (lambda (r) (alist-get 'needs_attention r)) unstaged)
      "Next: inspect the flagged reply under Unstaged. i acknowledges the inspected context; s stages the reply.")
     (unstaged "Next: inspect the replies under Unstaged; s stages the ones you want to publish.")
     ((and (magit-auto-review-owner--fixing-p)
           (seq-some
            (lambda (fix)
              (and (equal (alist-get 'status fix) "ready")
                   (not (alist-get 'superseded_by fix))
                   (seq-some
                    (lambda (key)
                      (let ((item (magit-auto-review-owner--feedback key)))
                        (and (equal (alist-get 'kind item) "thread")
                             (magit-auto-review--true-p (alist-get 'can_reply item))
                             (not (magit-auto-review--true-p (alist-get 'is_resolved item)))
                             (not (magit-auto-review--true-p (alist-get 'missing item)))
                             (magit-auto-review-owner--linked-commits fix key)
                             (not (seq-find (lambda (r) (equal (alist-get 'source r) key)) replies)))))
                    (magit-auto-review-owner--verified-keys fix))))
            (alist-get 'batches view)))
      "Next: a checks the pushed commits and stages fixed-in replies. P previews them for publication and resolution.")
     ((and batch (magit-auto-review-owner--fixing-p))
      (magit-auto-review-owner--next-step batch))
     ((seq-some (lambda (item) (magit-auto-review--true-p (alist-get 'attention item))) feedback)
      (if (magit-auto-review-owner--fixing-p)
          "Next: select feedback under Attention needed to act on it."
        "Next: inspect the feedback; c drafts a reply on a replyable item."))
     ((seq-some (lambda (reply)
                  (let ((item (magit-auto-review-owner--feedback (alist-get 'source reply))))
                    (and (equal (alist-get 'status reply) "published")
                         (equal (alist-get 'kind item) "thread")
                         (not (magit-auto-review--true-p (alist-get 'missing item)))
                         (not (magit-auto-review--true-p (alist-get 'is_resolved item)))
                         (magit-auto-review--true-p (alist-get 'can_resolve item))))) replies)
      "Next: inspect the published reply on its open thread. If the fix addresses the concern, x resolves that thread.")
     ((seq-some (lambda (item) (and (magit-auto-review-owner--own-available-p item)
                                    (equal (alist-get 'kind item) "thread")
                                    (magit-auto-review--true-p (alist-get 'can_reply item)))) feedback)
      "Next: expand your comments to inspect open threads. For a fix made outside Owner, c drafts a reply with its commit SHA.")
     (t (if (and replies (seq-every-p (lambda (r) (equal (alist-get 'status r) "published")) replies))
            "All saved replies are published."
          "No pending action in the saved view.")))))

(defun magit-auto-review-owner--render ()
  "Render owner state, retaining section folds and selected heading."
  (let* ((view magit-auto-review-owner--view)
         (old (magit-current-section))
         (selected (and old (cons (oref old type) (oref old value))))
         (old-group (when-let ((group (magit-auto-review-owner--at 'owner-group))) (oref group value)))
         (batches (reverse (alist-get 'batches view)))
         (history (cl-remove-if-not #'magit-auto-review-owner--batch-history-p batches))
         (latest (car batches))
         (active (cl-find-if-not #'magit-auto-review-owner--batch-history-p batches))
         (next-step (magit-auto-review-owner--dashboard-step view active))
         (round (and (magit-auto-review--true-p (alist-get 'auto_commit latest))
                     (not (memq latest history)) latest))
         (round-items (and round (delq nil (mapcar #'magit-auto-review-owner--feedback
                                                  (delete-dups (copy-sequence (alist-get 'items round)))))))
         (incoming (cl-set-difference (alist-get 'feedback view) round-items :test #'eq))
         (earlier (and round
                       (cl-remove-if-not
                        (lambda (batch)
                          (and (not (eq batch round)) (not (memq batch history))
                               (member (alist-get 'status batch) '("paused" "interrupted" "needs_attention"))
                               (alist-get 'items batch)
                               (cl-subsetp (alist-get 'items batch) (alist-get 'items round) :test #'equal)))
                        batches)))
         (inactive (cl-remove-if
                    (lambda (item) (or (magit-auto-review--true-p (alist-get 'attention item))
                                       (magit-auto-review-owner--own-available-p item)))
                    incoming))
         (resolved (cl-remove-if-not
                    (lambda (item) (magit-auto-review--true-p (alist-get 'is_resolved item))) inactive))
         (handled (cl-remove-if-not
                   (lambda (item) (equal (alist-get 'triage item) "handled"))
                   (cl-set-difference inactive resolved)))
         (deferred (cl-remove-if-not
                    (lambda (item) (equal (alist-get 'triage item) "deferred"))
                    (cl-set-difference inactive resolved)))
         (other (cl-set-difference inactive (append resolved handled deferred)))
         (folds (mapcar (lambda (s) (cons (cons (oref s type) (oref s value)) (oref s hidden)))
                        magit-auto-review-owner--sections))
         (inhibit-read-only t) target)
    (deactivate-mark)
    (setq magit-auto-review-owner--sections nil)
    (erase-buffer)
    (magit-insert-section (owner-root)
      (magit-auto-review-owner--heading (format "%s Owner · %s%s · %s" (magit-auto-review--change-label)
                                               (if (magit-auto-review--gitlab-p) "!" "#")
                                               (or (alist-get 'pr view) "?") (or (alist-get 'repository view) "")))
      (unless (magit-auto-review-owner--fixing-p)
        (insert (format "Fixing unavailable: %s\n" (alist-get 'reason (alist-get 'fixing view)))))
      (insert (cond
               ((process-live-p magit-auto-review-owner--process) "L progress · K cancel · ")
               ((seq-some (lambda (r) (and (equal (alist-get 'status r) "staged")
                                           (magit-auto-review--true-p (alist-get 'awaiting_push r))))
                          (alist-get 'replies view))
                (if magit-auto-review-owner--push-seen "" "C-u m Magit status · "))
               ((seq-some (lambda (r) (equal (alist-get 'status r) "unstaged")) (alist-get 'replies view))
                "e edit draft · s stage reply · ")
               ((seq-some (lambda (r) (equal (alist-get 'status r) "staged")) (alist-get 'replies view))
                "u unstage reply · P preview replies · ")
               ((and (magit-auto-review-owner--fixing-p)
                     (seq-some (lambda (i) (and (magit-auto-review--true-p (alist-get 'attention i))
                                                (magit-auto-review--true-p (alist-get 'actionable i)))) incoming))
                "f fix · C-u f fix/commit/replies · ")
               (t ""))
              "? actions · M toolkit\n")
      (insert next-step "\n")
      (when (magit-auto-review--gitlab-p)
        (dolist (action (alist-get 'actions view))
          (when (member (alist-get 'status action) '("submitting" "ambiguous"))
            (insert (format "Reply publication blocked: %s · reply %s · delivery %s. O recovers receipts; an empty lookup does not authorize resend.\n"
                            (alist-get 'id action) (alist-get 'reply action) (or (alist-get 'delivery action) "unknown"))))))
      (magit-insert-section section (owner-group "metadata" t)
        (push section magit-auto-review-owner--sections)
        (magit-auto-review-owner--heading "Session metadata")
        (insert (format "%s last checked: %s\n" (magit-auto-review--forge-label) (or (alist-get 'checked_at view) "never; G fetches feedback")))
        (when (and latest (not round))
          (let ((count (length (alist-get 'items latest))))
            (insert (format "Latest fix: %d feedback %s · %s%s\n"
                            count (if (= count 1) "item" "items")
                            (magit-auto-review-owner--batch-label latest)
                            (magit-auto-review-owner--batch-commit-label latest)))))
        (let ((published-threads
               (delete-dups (cl-loop for r in (alist-get 'replies view)
                                     when (and (equal (alist-get 'status r) "published") (alist-get 'commits r)
                                               (equal (alist-get 'kind (alist-get 'target r)) "reply"))
                                     collect (alist-get 'source r)))))
          (when (and published-threads
                     (cl-every (lambda (key) (magit-auto-review--true-p
                                              (alist-get 'is_resolved (magit-auto-review-owner--feedback key))))
                               published-threads))
            (insert (format "Fix replies published · %d %s resolved.\n" (length published-threads)
                            (if (= (length published-threads) 1) "thread" "threads")))))
        (dolist (line (magit-auto-review-owner--settings-lines
                       (or (alist-get 'effective_settings view) (alist-get 'settings view))))
          (insert line "\n"))
        (when (alist-get 'worktree view)
          (insert (format "Worktree: %s\nPush target: %s · %s\n" (alist-get 'worktree view)
                          (or (alist-get 'repository (alist-get 'push_target view)) "unavailable")
                          (alist-get 'branch (alist-get 'push_target view))))
          (let ((remotes (alist-get 'remotes (alist-get 'push_target view))))
            (insert (cond ((= (length remotes) 1) (format "Matching push remote: %s (inspect the destination in Magit)\n" (car remotes)))
                          (remotes (format "Ambiguous push remotes: %s; choose in Magit\n" (string-join remotes ", ")))
                          (t "No matching push remote recorded; configure the displayed destination in Magit\n"))))))
      (when round
        (let* ((status (alist-get 'status round))
               (stopped (member status '("paused" "needs_attention" "interrupted")))
               (replies (cl-remove-if-not (lambda (reply) (equal (alist-get 'batch reply) (alist-get 'id round)))
                                          (alist-get 'replies view))))
          (insert (format "Current automatic fix round · %d %s · %s\n"
                          (length round-items) (if (= (length round-items) 1) "finding" "findings")
                          (magit-auto-review-owner--batch-label round)))
          (when-let ((previous (car earlier)))
            (insert "Earlier round: " (or (alist-get 'error previous)
                                          (magit-auto-review-owner--pause-reason previous))
                    " Its findings are included in the current round.\n"))
          (when stopped (insert "Stopped because: " (magit-auto-review-owner--pause-reason round) "\n"))
          (when (or stopped (magit-auto-review-owner--auto-pending-p round))
            (let ((round-step (magit-auto-review-owner--next-step round)))
              (unless (equal round-step next-step) (insert round-step "\n"))))
          (insert (format "Fix replies: %d drafted · %d staged · %d published\n"
                          (cl-count "unstaged" replies :key (lambda (r) (alist-get 'status r)) :test #'equal)
                          (cl-count "staged" replies :key (lambda (r) (alist-get 'status r)) :test #'equal)
                          (cl-count "published" replies :key (lambda (r) (alist-get 'status r)) :test #'equal)))))
      (insert "\n")
      (let ((items (cl-remove-if-not (lambda (i) (magit-auto-review--true-p (alist-get 'attention i))) incoming)))
        (magit-insert-section section (owner-group "attention" t)
          (push section magit-auto-review-owner--sections)
          (magit-auto-review-owner--heading (format "Attention needed (%d)" (length items)))
          (mapc #'magit-auto-review-owner--insert-feedback items)
          (unless items (insert (format "No attention items in the saved snapshot. G fetches %s; o in Reviewer sends local findings here.\n" (magit-auto-review--forge-label))))))
      (let ((items (cl-remove-if-not #'magit-auto-review-owner--own-available-p incoming)))
        (when items
          (magit-insert-section section (owner-group "own" t)
            (push section magit-auto-review-owner--sections)
            (magit-auto-review-owner--heading (format "Your %s comments (%d)" (magit-auto-review--forge-label) (length items)))
            (when (seq-some (lambda (i) (or (not (magit-auto-review--gitlab-p))
                                            (magit-auto-review--true-p (alist-get 'can_reply i)))) items)
              (insert "For a pushed fix, select its thread and press c to draft a reply with the commit SHA. Save with C-c C-c, stage with s, then P to preview.\n"))
            (when (magit-auto-review-owner--drafts-for-feedback (mapcar (lambda (i) (alist-get 'key i)) items))
              (insert "s stages draft replies for the selected comments.\n"))
            (when (seq-some (lambda (i) (magit-auto-review--true-p (alist-get 'can_resolve i))) items)
              (insert "After publishing the reply, x resolves the selected thread.\n"))
            (mapc #'magit-auto-review-owner--insert-feedback items))))
      (magit-insert-section section (owner-group "fixes" t)
        (push section magit-auto-review-owner--sections)
        (let ((active (cl-set-difference batches (append history earlier) :test #'eq)))
          (magit-auto-review-owner--heading (if round "Fix progress" (format "Fixes (%d)" (length active))))
          (when round
            (magit-auto-review-owner--insert-round-progress round round-items)
            (insert "Round details\n"))
          (mapc #'magit-auto-review-owner--insert-batch active)
          (unless active (insert "No unfinished fixes. Completed fixes are under History.\n"))))
      (magit-insert-section section (owner-group "replies" t)
        (push section magit-auto-review-owner--sections)
        (magit-auto-review-owner--heading "Replies")
        (dolist (status '("unstaged" "staged" "published"))
          (magit-insert-section section (owner-reply-group status t)
            (push section magit-auto-review-owner--sections)
            (magit-auto-review-owner--heading (capitalize status) 'magit-auto-review-owner-subheading)
            (dolist (reply (cl-remove-if-not (lambda (r) (equal (alist-get 'status r) status)) (alist-get 'replies view)))
              (magit-insert-section section (owner-reply (alist-get 'id reply) t)
                (push section magit-auto-review-owner--sections)
                (magit-auto-review-owner--heading (format "Reply to %s%s" (alist-get 'source reply)
                                             (if (magit-auto-review--true-p (alist-get 'awaiting_push reply)) " · Awaiting push" ""))
                  (if (equal status "published") 'magit-auto-review-owner-item 'magit-auto-review-owner-attention))
                (when (alist-get 'needs_attention reply) (insert (alist-get 'needs_attention reply) "\n"))
                (insert (alist-get 'body reply) "\n\n")
                (when (alist-get 'receipt reply) (insert (or (alist-get 'html_url (alist-get 'receipt reply)) "") "\n")))))))
      (magit-insert-section section (owner-group "deferred" t)
        (push section magit-auto-review-owner--sections)
        (magit-auto-review-owner--heading (format "Deferred findings (%d)" (length deferred)))
        (mapc #'magit-auto-review-owner--insert-feedback deferred))
      (magit-insert-section section (owner-group "history" t)
        (push section magit-auto-review-owner--sections)
        (magit-auto-review-owner--heading "History")
        (dolist (group
                 `(("earlier-rounds" "Earlier fix rounds for these findings" ,earlier magit-auto-review-owner--insert-batch)
                   ("completed" "Completed fixes"
                    ,(cl-remove-if (lambda (batch) (alist-get 'superseded_by batch)) history)
                    magit-auto-review-owner--insert-batch)
                   ("handled" "Handled findings" ,handled magit-auto-review-owner--insert-feedback)
                   ("resolved" "Resolved findings" ,resolved magit-auto-review-owner--insert-feedback)
                   ("superseded" "Superseded fixes"
                    ,(cl-remove-if-not (lambda (batch) (alist-get 'superseded_by batch)) history)
                    magit-auto-review-owner--insert-batch)
                   ("other" "Other feedback" ,other magit-auto-review-owner--insert-feedback)))
          (pcase-let ((`(,id ,title ,items ,insert-function) group))
            (when (or items (member id '("completed" "handled")))
              (magit-insert-section section (owner-history-group id t)
                (push section magit-auto-review-owner--sections)
                (magit-auto-review-owner--heading (format "%s (%d)" title (length items)) 'magit-auto-review-owner-subheading)
                (mapc insert-function items)))))))
    (dolist (section magit-auto-review-owner--sections)
      (let* ((key (cons (oref section type) (oref section value))) (saved (assoc key folds)))
        (if (and saved (not (cdr saved))) (magit-section-show section) (magit-section-hide section))
        (when (equal key selected) (setq target section))))
    (when (and target (not (equal old-group "history")))
      (let ((parent target))
        (while (and parent (not (eq (oref parent type) 'owner-group)))
          (setq parent (oref parent parent)))
        (when (and parent (equal (oref parent value) "history")) (setq target parent))))
    (goto-char (if target (oref target start) (point-min)))
    (set-buffer-modified-p nil)))

(defun magit-auto-review-owner--insert-report (report)
  "Insert a structured verification REPORT or a saved artifact path."
  (cond
   ((stringp report) (insert "Report artifact: " report "\n"))
   ((consp report)
    (insert (or (alist-get 'summary report) "") "\n")
    (dolist (outcome (alist-get 'outcomes report))
      (insert (format "%s: %s — %s\n" (alist-get 'item outcome) (alist-get 'status outcome) (alist-get 'evidence outcome))))
    (dolist (check (alist-get 'checks report)) (insert "Checked: " check "\n"))
    (dolist (finding (alist-get 'blocking report)) (insert "Blocking: " finding "\n")))))

(defun magit-auto-review-owner--accept (view)
  "Adopt VIEW and render it."
  (setq magit-auto-review-owner--view view
        magit-auto-review-owner--push-seen (magit-auto-review-owner--push-visible-p view)
        magit-auto-review--repository (alist-get 'repository view)
        magit-auto-review--target (alist-get 'pr view))
  (setq magit-auto-review--project (alist-get 'forge_project view)
        magit-auto-review--forge (or (alist-get 'forge (alist-get 'forge_project view)) "github")
        magit-auto-review--capabilities (alist-get 'capabilities view)
        mode-name (concat (magit-auto-review--change-label) " Owner"))
  (magit-auto-review-owner--render))

;;;###autoload
(defun magit-auto-review-owner (&optional pr)
  "Open owner toolkit for PR in the current repository."
  (interactive)
  (magit-auto-review-owner-open (or (magit-toplevel) default-directory)
                               (or pr magit-auto-review--target (read-string "PR/MR number or URL: "))
                               magit-auto-review--repository magit-auto-review--forge))

(defun magit-auto-review-owner-open (directory number &optional repository forge)
  "Open cached owner state for NUMBER in DIRECTORY and REPOSITORY."
  (let ((view (magit-auto-review--call `((command . "owner-open") (cwd . ,directory) (pr . ,number)
                                       (repository . ,repository) (forge . ,forge) (defaults . ,(magit-auto-review--default-settings))))))
    (magit-auto-review-owner--show view directory)))

(defun magit-auto-review-owner--show (view directory &optional handoff)
  "Open VIEW for DIRECTORY folded and refresh it, or focus a local HANDOFF."
  (let ((buffer (get-buffer-create (format "*%s Owner %s #%s (%s)*"
                                         (if (equal (alist-get 'forge (alist-get 'forge_project view)) "gitlab") "MR" "PR") (alist-get 'repository view)
                                         (alist-get 'pr view) (abbreviate-file-name directory)))))
    (pop-to-buffer buffer)
    (unless (derived-mode-p 'magit-auto-review-owner-mode)
      (magit-auto-review-owner-mode)
      (setq default-directory directory))
    (magit-auto-review-owner--accept view)
    (unless handoff
      (dolist (section magit-auto-review-owner--sections)
        (magit-section-hide section))
      (goto-char (point-min))
      (unless (process-live-p magit-auto-review-owner--process)
        (magit-auto-review-owner-fetch)))))

(defun magit-auto-review-owner-show-import (result directory)
  "Display handoff RESULT in DIRECTORY and focus the first imported item."
  (magit-auto-review-owner--show (alist-get 'owner result) directory t)
  (let ((sections (mapcar (lambda (key)
                            (cl-find-if (lambda (s) (and (eq (oref s type) 'owner-feedback)
                                                        (equal (oref s value) key)))
                                        magit-auto-review-owner--sections))
                          (alist-get 'items result))))
    (when (and sections (cl-every #'identity sections))
      (magit-section-show (oref (car sections) parent))
      (goto-char (oref (car sections) start))
      (deactivate-mark))
    (setq header-line-format (format " %d local finding(s) imported · f fixes the item at point; select a group or region for a batch" (length sections)))
    (message "%s" header-line-format)))

(defun magit-auto-review-owner-refresh ()
  "Reload results and reconcile local fix commits without network access."
  (interactive)
  (let* ((running (process-live-p magit-auto-review-owner--process))
         (view (magit-auto-review--call
                (magit-auto-review-owner--request (if running "owner-read" "owner-reconcile"))))
         (result (alist-get 'reconciliation view)))
    (magit-auto-review-owner--accept view)
    (when result
      (setq header-line-format
            (concat " " (pcase (alist-get 'status result)
                           ("busy" "Owner operation running · progress reloaded")
                           ("unavailable" (concat "Commit check unavailable: " (alist-get 'reason result)))
                           (_ (format "Local commits checked · %d committed groups · %d findings moved to History · %d reopened"
                                      (or (alist-get 'committed_batches result) 0)
                                      (length (alist-get 'handled_items result))
                                      (length (alist-get 'reopened_items result)))))
                    (when (cl-some (lambda (reply) (and (equal (alist-get 'status reply) "staged")
                                                        (magit-auto-review--true-p (alist-get 'awaiting_push reply))))
                                   (alist-get 'replies view))
                      (concat " · " (magit-auto-review-owner--push-step)))))
      (message "%s" header-line-format))))

(defun magit-auto-review-owner--progress (message)
  "Append MESSAGE with its time and PR identity to the owner progress log."
  (let ((origin (current-buffer))
        (name (format "*%s Owner progress*" (magit-auto-review--change-label)))
        (prefix (format "[%s] %s #%s · " (format-time-string "%Y-%m-%d %H:%M:%S UTC" nil t)
                        (alist-get 'repository magit-auto-review-owner--view)
                        (alist-get 'pr magit-auto-review-owner--view))))
    (with-current-buffer (get-buffer-create name)
      (magit-auto-review--copy-identity origin)
      (let ((inhibit-read-only t))
        (goto-char (point-max))
        (insert prefix message "\n")))))

(defun magit-auto-review-owner--refresh-summary (view)
  "Describe freshly fetched VIEW, including push confirmations."
  (let* ((replies (alist-get 'replies view))
         (confirmed (cl-count-if
                     (lambda (reply)
                       (and (magit-auto-review--true-p (alist-get 'push_confirmed reply))
                            (magit-auto-review--true-p
                             (alist-get 'awaiting_push (magit-auto-review-owner--reply (alist-get 'id reply)))))) replies))
         (magit-auto-review-owner--view view)
         (active (cl-find-if-not #'magit-auto-review-owner--batch-history-p (reverse (alist-get 'batches view)))))
    (concat (if (> confirmed 0) (format "Push confirmed for %d reply(s). " confirmed) (concat (magit-auto-review--forge-label) " refreshed. "))
            (magit-auto-review-owner--dashboard-step view active))))

(defun magit-auto-review-owner--start (request &optional callback)
  "Run REQUEST asynchronously, optionally passing its result to CALLBACK."
  (when (process-live-p magit-auto-review-owner--process) (user-error "An owner operation is already running"))
  (when (member (alist-get 'command request) '("owner-fix" "owner-prepare-commit" "owner-associate"))
    (magit-auto-review-owner--require-fixing))
  (when (and (equal (alist-get 'command request) "owner-fix")
             (if (assq 'auto_commit request)
                 (magit-auto-review--true-p (alist-get 'auto_commit request))
               (magit-auto-review--true-p
                (alist-get 'auto_commit (cl-find (alist-get 'batch request) (alist-get 'batches magit-auto-review-owner--view)
                                                 :key (lambda (batch) (alist-get 'id batch)) :test #'equal)))))
    (when-let ((path (alist-get 'worktree magit-auto-review-owner--view)))
      (let ((default-directory (file-name-as-directory path)))
        (when (magit-commit-message-buffer)
          (user-error "Finish or cancel the existing Magit commit editor before automatic completion")))))
  (deactivate-mark)
  (setq magit-auto-review-owner--retry request header-line-format " Owner operation running…")
  (let ((scope (cond ((alist-get 'items request) (format " · %d feedback item(s)" (length (alist-get 'items request))))
                     ((alist-get 'retry_final_recovery request) " · retrying final recovery")
                     ((alist-get 'replan request) " · replanning selected batch")
                     ((alist-get 'batch request) " · resuming selected batch")
                     (t ""))))
    (setq header-line-format (format " Starting %s%s…" (alist-get 'command request) scope))
    (magit-auto-review-owner--progress (format "Starting %s%s%s" (alist-get 'command request) scope
                                             (if (magit-auto-review--true-p (alist-get 'auto_commit request)) " · Auto commit and staged replies" ""))))
  (setq magit-auto-review-owner--process
        (magit-auto-review--async
         request
         (lambda (event)
           (when (equal (alist-get 'type event) "started")
             (setq magit-auto-review-owner--operation (alist-get 'operation_id event)))
           (when (alist-get 'message event)
             (setq header-line-format (concat " " (alist-get 'message event)))
             (magit-auto-review-owner--progress (alist-get 'message event))))
         (lambda (result)
           (setq magit-auto-review-owner--process nil magit-auto-review-owner--operation nil)
           (let* ((batches (alist-get 'batches result))
                  (batch (if-let ((id (alist-get 'batch request)))
                             (cl-find id batches :key (lambda (b) (alist-get 'id b)) :test #'equal)
                           (car (last batches))))
                  (conclusion (cond
                               ((and (equal (alist-get 'command request) "owner-fix") batch)
                                (let ((magit-auto-review-owner--view result)) (magit-auto-review-owner--fix-conclusion batch)))
                               ((equal (alist-get 'command request) "owner-refresh")
                                (magit-auto-review-owner--refresh-summary result))
                               (t "Owner operation complete"))))
             (setq header-line-format (concat " " conclusion))
             (magit-auto-review-owner--progress conclusion)
             (if callback (funcall callback result) (magit-auto-review-owner--accept result))))
         (lambda (error)
           (setq magit-auto-review-owner--process nil magit-auto-review-owner--operation nil
                 header-line-format (concat " " (magit-auto-review--error-message error))
                 magit-auto-review-owner--trust (alist-get 'trusted_snapshot (nth 3 error))
                 magit-auto-review-owner--trust-paths (alist-get 'paths (nth 3 error))
                 magit-auto-review-owner--trust-diff (alist-get 'diff (nth 3 error)))
           (when (and (equal (nth 2 error) "unpublished_commit")
                      (equal (alist-get 'command request) "owner-prepare"))
             (setq header-line-format (concat header-line-format " " (magit-auto-review-owner--push-step))))
           (magit-auto-review-owner--progress (concat "Owner operation stopped:" header-line-format))
           (ignore-errors (magit-auto-review-owner--accept
                           (magit-auto-review--call (magit-auto-review-owner--request "owner-read"))))
           (when magit-auto-review-owner--trust (message "%s; T inspects and trusts the changed configuration" header-line-format))))))

(defun magit-auto-review-owner-fetch () "Fetch GitHub feedback explicitly." (interactive)
  (magit-auto-review-owner--start (magit-auto-review-owner--request "owner-refresh")))
(defun magit-auto-review-owner-fix (&optional automatic)
  "Plan, fix, and review selected feedback.
With AUTOMATIC, also commit and stage replies."
  (interactive "P")
  (let* ((root (and (not (use-region-p)) (magit-current-section)
                    (eq (oref (magit-current-section) type) 'owner-root)))
         (keys (cl-remove-if-not
                (lambda (k)
                  (let ((item (magit-auto-review-owner--feedback k)))
                    (and (magit-auto-review--true-p (alist-get 'actionable item))
                         (or (not root) (magit-auto-review--true-p (alist-get 'attention item))))))
                (magit-auto-review-owner--selected 'owner-feedback))))
    (unless keys (user-error "No actionable feedback in this selection"))
    (magit-auto-review-owner--start (magit-auto-review-owner--request "owner-fix" `(items . ,(vconcat keys))
                                   `(auto_commit . ,(if automatic t :false))))))
(defun magit-auto-review-owner-verify () "Verify selected concerns without changing code." (interactive)
  (magit-auto-review-owner--start (magit-auto-review-owner--request "owner-fix" '(verify_only . t)
                              `(items . ,(vconcat (magit-auto-review-owner--selected 'owner-feedback))))))

(defun magit-auto-review-owner--batch-id ()
  "Return the selected or related batch, or the latest saved batch."
  (or (alist-get 'id (magit-auto-review-owner--report-batch))
      (user-error "No saved fix batch")))
(defun magit-auto-review-owner--resume (&rest fields)
  "Resume the selected batch with FIELDS."
  (magit-auto-review-owner--start
   (apply #'magit-auto-review-owner--request "owner-fix"
          `(batch . ,(magit-auto-review-owner--batch-id)) fields)))
(defun magit-auto-review-owner--group-resumes ()
  "Return unfinished fixes represented by the current dashboard heading."
  (when-let ((section (and (not (use-region-p)) (magit-current-section))))
    (let ((group (and (eq (oref section type) 'owner-group) (oref section value))))
      (when (or (eq (oref section type) 'owner-root) (member group '("fixes" "attention" "own")))
        (let ((feedback (when (member group '("attention" "own"))
                          (condition-case nil (magit-auto-review-owner--selected 'owner-feedback)
                            (user-error nil)))))
          (cl-loop for batch in (reverse (alist-get 'batches magit-auto-review-owner--view))
                   unless (or (magit-auto-review-owner--batch-history-p batch)
                              (and (alist-get 'commit_match batch)
                                   (not (magit-auto-review-owner--auto-pending-p batch))))
                   when (or (not (member group '("attention" "own")))
                            (cl-intersection feedback (alist-get 'items batch) :test #'equal))
                   collect batch))))))

(defun magit-auto-review-owner--resume-target ()
  "Resolve the selected fix, asking which one when a heading represents several."
  (or (magit-auto-review-owner--batch-at-point)
      (let ((matches (if (equal (and (magit-auto-review-owner--at 'owner-group)
                                     (oref (magit-auto-review-owner--at 'owner-group) value)) "fixes")
                         (cl-remove-if-not
                          (lambda (batch)
                            (cl-some (lambda (section)
                                       (and (eq (oref section type) 'owner-batch)
                                            (equal (oref section value) (alist-get 'id batch))
                                            (equal (oref (oref section parent) value) "fixes")))
                                     magit-auto-review-owner--sections))
                          (magit-auto-review-owner--group-resumes))
                       (magit-auto-review-owner--group-resumes))))
        (cond ((null matches) (user-error "Move to an unfinished fix under Fixes or its feedback"))
              ((null (cdr matches)) (car matches))
              (t (let ((choices
                        (mapcar (lambda (batch)
                                  (let ((tasks (alist-get 'tasks batch)))
                                    (cons (format "%s · %d/%d tasks complete · %s · %s"
                                                  (capitalize (alist-get 'status batch))
                                                  (cl-count "complete" tasks :key (lambda (task) (alist-get 'status task)) :test #'equal)
                                                  (length tasks) (alist-get 'created_at batch) (alist-get 'id batch))
                                          batch)))
                                matches)))
                   (or (cdr (assoc (completing-read "Resume fix: " choices nil t) choices))
                       (user-error "Choose a fix to resume"))))))))

(defun magit-auto-review-owner-resume (&optional choose-mode)
  "Resume the selected fix; with CHOOSE-MODE select automatic or manual completion."
  (interactive "P")
  (let ((batch (magit-auto-review-owner--resume-target)))
    (when (alist-get 'superseded_by batch)
      (user-error "This unused batch was superseded by newer verified fixes; no resume is needed"))
    (when (and (alist-get 'commit_match batch) (not choose-mode)
               (not (magit-auto-review-owner--auto-pending-p batch)))
      (user-error "This fix is already committed; m inspects it in Magit"))
    (let ((request (magit-auto-review-owner--request "owner-fix" `(batch . ,(alist-get 'id batch)))))
      (when (magit-auto-review--true-p (alist-get 'can_retry_final_recovery batch))
        (setf (alist-get 'retry_final_recovery request) t))
      (when choose-mode
        (let ((choice (completing-read "Resume with: " '("Automatic commits and staged replies" "Manual commits") nil t nil nil
                                       (if (magit-auto-review--true-p (alist-get 'auto_commit batch))
                                           "Automatic commits and staged replies" "Manual commits"))))
          (setf (alist-get 'auto_commit request) (if (equal choice "Manual commits") :false t))))
      (magit-auto-review-owner--start request))))
(defun magit-auto-review-owner-adopt () "Adopt inspected manual changes and reverify." (interactive)
  (when (yes-or-no-p "Adopt current owner worktree changes and reverify affected outcomes? ")
    (magit-auto-review-owner--resume '(adopt . t))))
(defun magit-auto-review-owner-replan () "Replan unfinished work against accumulated changes." (interactive)
  (magit-auto-review-owner--resume '(replan . t)))
(defun magit-auto-review-owner-skip () "Skip the selected task and resume independent work." (interactive)
  (let ((task (magit-auto-review-owner--at 'owner-task)))
    (unless task (user-error "Choose a task to skip"))
    (magit-auto-review-owner--resume `(skip . ,(vector (oref task value))))))

(defun magit-auto-review-owner--mutate (operation &rest fields)
  "Apply local OPERATION with FIELDS."
  (magit-auto-review-owner--accept
   (magit-auto-review--call (apply #'magit-auto-review-owner--request "owner-mutate" `(operation . ,operation) fields))))
(defun magit-auto-review-owner-defer () "Defer selected feedback locally." (interactive)
  (magit-auto-review-owner--mutate "defer" `(items . ,(vconcat (magit-auto-review-owner--selected 'owner-feedback)))))
(defun magit-auto-review-owner-restore () "Restore deferred feedback to attention." (interactive)
  (magit-auto-review-owner--mutate "restore" `(items . ,(vconcat (magit-auto-review-owner--selected 'owner-feedback)))))
(defun magit-auto-review-owner--handling-keys ()
  "Return feedback selected directly or covered by the verified fix at point."
  (or (condition-case nil (magit-auto-review-owner--selected 'owner-feedback) (user-error nil))
      (when (and (not (use-region-p)) (magit-auto-review-owner--at 'owner-batch))
        (let* ((batch (magit-auto-review-owner--batch-at-point))
               (unit (magit-auto-review-owner--commit-unit-at-point))
               (task-section (magit-auto-review-owner--at 'owner-task))
               (task (and task-section (cl-find (oref task-section value) (alist-get 'tasks batch)
                                                :key (lambda (value) (alist-get 'id value)) :test #'equal))))
          (when (and (equal (alist-get 'status batch) "ready")
                     (not (magit-auto-review--true-p (alist-get 'discussion_stale batch))))
            (cl-remove-if-not (lambda (key) (member key (alist-get 'items (or unit task batch))))
                              (magit-auto-review-owner--verified-keys batch)))))))

(defun magit-auto-review-owner-handled ()
  "Finish selected feedback or a verified fix locally, retaining its history."
  (interactive)
  (let ((keys (magit-auto-review-owner--handling-keys)))
    (unless keys (user-error "Select feedback or a verified fix result to mark handled"))
    (setq keys (cl-remove-if (lambda (key) (equal (alist-get 'triage (magit-auto-review-owner--feedback key)) "handled")) keys))
    (unless keys (user-error "Selected feedback is already handled locally"))
    (magit-auto-review-owner--mutate "handled" `(items . ,(vconcat keys)))
    (setq header-line-format (format " Done locally · %d feedback item(s) moved to History" (length keys)))
    (magit-auto-review-owner--progress (string-trim header-line-format))
    (message "%s" header-line-format)))
(defun magit-auto-review-owner-acknowledge () "Acknowledge inspected feedback or reply context." (interactive)
  (if (magit-auto-review-owner--at 'owner-reply)
      (magit-auto-review-owner--mutate "acknowledge-reply" `(replies . ,(vconcat (magit-auto-review-owner--selected 'owner-reply))))
    (magit-auto-review-owner--mutate "acknowledge" `(items . ,(vconcat (magit-auto-review-owner--selected 'owner-feedback))))))
(defun magit-auto-review-owner--drafts-for-feedback (keys)
  "Return IDs of unstaged replies to feedback KEYS."
  (cl-loop for reply in (alist-get 'replies magit-auto-review-owner--view)
           when (and (member (alist-get 'source reply) keys)
                     (equal (alist-get 'status reply) "unstaged"))
           collect (alist-get 'id reply)))

(defun magit-auto-review-owner-stage ()
  "Stage selected replies or draft replies to selected own comments."
  (interactive)
  (let ((ids (if (equal (and-let* ((group (magit-auto-review-owner--at 'owner-group)))
                          (oref group value)) "own")
                 (magit-auto-review-owner--drafts-for-feedback
                  (magit-auto-review-owner--selected 'owner-feedback))
               (magit-auto-review-owner--selected 'owner-reply))))
    (unless ids (user-error "No draft replies to the selected comments"))
    (magit-auto-review-owner--mutate "stage" `(replies . ,(vconcat ids)))))
(defun magit-auto-review-owner-unstage () "Unstage selected replies." (interactive)
  (magit-auto-review-owner--mutate "unstage" `(replies . ,(vconcat (magit-auto-review-owner--selected 'owner-reply)))))

(defvar magit-auto-review-owner-edit-mode-map
  (let ((map (make-sparse-keymap)))
    (set-keymap-parent map text-mode-map)
    (define-key map (kbd "C-c C-c") #'magit-auto-review-owner-save-reply)
    (define-key map (kbd "C-c C-k") #'kill-current-buffer)
    (define-key map (kbd "C-c C-r") #'magit-auto-review-owner-rebase-reply)
    map))
(define-derived-mode magit-auto-review-owner-edit-mode text-mode "Owner Reply"
  "Edit a local reply; failed saves leave the text intact."
  (setq header-line-format " C-c C-c save locally · C-c C-k cancel · C-c C-r refresh save revision"))

(defun magit-auto-review-owner--editor (request body)
  "Open an editable BODY backed by REQUEST."
  (let ((origin (current-buffer)) (buffer (generate-new-buffer "*Owner reply*")))
    (pop-to-buffer buffer)
    (magit-auto-review-owner-edit-mode)
    (magit-auto-review--copy-identity origin)
    (setq magit-auto-review-owner--editor-origin origin magit-auto-review-owner--editor-request request)
    (insert body)
    (set-buffer-modified-p nil)))
(defun magit-auto-review-owner-compose () "Compose a reply to the selected feedback." (interactive)
  (let ((keys (magit-auto-review-owner--selected 'owner-feedback)))
    (unless (= 1 (length keys)) (user-error "Choose one conversation"))
    (when (member (alist-get 'kind (magit-auto-review-owner--feedback (car keys))) '("local_review" "issue_plan"))
      (user-error "Local findings have no remote reply destination; select a conversation"))
    (when (and (magit-auto-review--gitlab-p)
               (not (magit-auto-review--true-p (alist-get 'can_reply (magit-auto-review-owner--feedback (car keys))))))
      (user-error "GitLab does not permit replying to this feedback"))
    (magit-auto-review-owner--editor (magit-auto-review-owner--request "owner-mutate" '(operation . "reply") `(item . ,(car keys))) "")))
(defun magit-auto-review-owner-edit () "Edit a saved unpublished reply." (interactive)
  (let* ((ids (magit-auto-review-owner--selected 'owner-reply)) (reply (magit-auto-review-owner--reply (car ids))))
    (unless (and (= 1 (length ids)) (not (equal (alist-get 'status reply) "published"))) (user-error "Choose one unpublished reply"))
    (magit-auto-review-owner--editor (magit-auto-review-owner--request "owner-mutate" '(operation . "edit") `(reply . ,(car ids))) (alist-get 'body reply))))
(defun magit-auto-review-owner-save-reply () "Save locally, preserving text on stale-save errors." (interactive)
  (let* ((request (copy-tree magit-auto-review-owner--editor-request))
         (origin magit-auto-review-owner--editor-origin) (editor (current-buffer)))
    (setf (alist-get 'body request) (buffer-string))
    (let ((view (magit-auto-review--call request)))
      (when (buffer-live-p origin)
        (with-current-buffer origin (magit-auto-review-owner--accept view))
        (pop-to-buffer origin))
      (with-current-buffer editor (set-buffer-modified-p nil))
      (kill-buffer editor))))
(defun magit-auto-review-owner-rebase-reply () "Explicitly refresh the revision for retained editor text." (interactive)
  (let ((view (magit-auto-review--call `((command . "owner-read") (session . ,(alist-get 'session magit-auto-review-owner--editor-request))))))
    (when (yes-or-no-p "Use the latest revision for this retained text (saving may replace newer draft wording)? ")
      (setf (alist-get 'revision magit-auto-review-owner--editor-request) (alist-get 'revision view)))))

(defun magit-auto-review-owner-diff (&optional current)
  "Inspect a logical fix, task, or batch; CURRENT shows partial changes."
  (interactive "P")
  (let* ((origin (current-buffer))
         (task (magit-auto-review-owner--at 'owner-task))
         (unit (magit-auto-review-owner--commit-unit-at-point))
         (result (magit-auto-review--call (magit-auto-review-owner--request "owner-diff"
                  `(batch . ,(magit-auto-review-owner--batch-id)) `(task . ,(and task (oref task value)))
                  `(unit . ,(alist-get 'id unit))
                  `(current . ,(if current t :false))))))
    (pop-to-buffer (get-buffer-create "*Owner fix diff*"))
    (let ((inhibit-read-only t)) (erase-buffer) (insert (alist-get 'diff result)) (diff-mode) (view-mode 1)
      (magit-auto-review--copy-identity origin))))
(defun magit-auto-review-owner--push-header ()
  "Show the PR destination and upstream action in an owner Magit buffer."
  (let* ((view magit-auto-review-owner--handoff)
         (branch (magit-get-current-branch))
         (target (alist-get 'push_target view))
         (remote (and branch (magit-get "branch" branch "remote")))
         (merge (and branch (magit-get "branch" branch "merge")))
         (matches (and (member remote (alist-get 'remotes target))
                       (equal merge (concat "refs/heads/" (alist-get 'branch target))))))
    (if (not (equal branch (alist-get 'branch view)))
        (magit-insert-push-branch-header)
      (insert (format "Push PR:  %s · %s\n"
                      (if matches (concat remote "/" (alist-get 'branch target))
                        (format "%s / %s" (or (alist-get 'repository target) "unknown repository")
                                (or (alist-get 'branch target) "unknown branch")))
                      (if matches "P u (upstream)" "configure this upstream before pushing"))))))

(defun magit-auto-review-owner-open-checkout ()
  "Open the live Owner checkout in Dired without preparing a commit."
  (interactive)
  (magit-auto-review--open-checkout
   "owner" (alist-get 'session magit-auto-review-owner--view)))

(defun magit-auto-review-owner-magit (&optional inspect)
  "Stage the selected logical fix or the batch's next commit in native Magit.
With prefix INSPECT, open status only.  Existing commit messages are retained."
  (interactive "P")
  (unless inspect (magit-auto-review-owner--require-fixing))
  (let* ((path (alist-get 'worktree magit-auto-review-owner--view))
         (view magit-auto-review-owner--view)
         (batch (magit-auto-review-owner--batch-at-point))
         (unit (magit-auto-review-owner--commit-unit-at-point))
         (feedback (magit-auto-review-owner--at 'owner-feedback))
         (task (magit-auto-review-owner--at 'owner-task))
         (running (process-live-p magit-auto-review-owner--process))
         prepared editor)
    (unless (and path (file-directory-p path)) (user-error "Run a fix to prepare the owner worktree first"))
    (let ((default-directory (file-name-as-directory path)))
      (setq editor (magit-commit-message-buffer)))
    (unless (or inspect running editor)
      (condition-case error
          (progn
            (setq prepared (magit-auto-review--call
                            (magit-auto-review-owner--request "owner-prepare-commit"
                              `(batch . ,(alist-get 'id batch))
                              `(unit . ,(alist-get 'id unit))
                              `(item . ,(and feedback (oref feedback value)))
                              `(task . ,(and task (oref task value))))))
            (setq view (alist-get 'owner prepared))
            (magit-auto-review-owner--accept view))
        (magit-auto-review-api-error
         (setq prepared `((reason . ,(magit-auto-review--error-message error)))))))
    (with-current-buffer (magit-status-setup-buffer path)
      (setq-local magit-auto-review-owner--handoff view)
      (setq-local magit-status-headers-hook
                  (cons #'magit-auto-review-owner--push-header
                        (remq #'magit-auto-review-owner--push-header
                              (remq #'magit-insert-push-branch-header magit-status-headers-hook))))
      (magit-refresh)
      (cond
       ((and editor (not inspect)) (pop-to-buffer editor))
       ((magit-auto-review--true-p (alist-get 'ready prepared))
        (when (alist-get 'position prepared)
          (message "Preparing fix commit %d of %d" (alist-get 'position prepared) (alist-get 'total prepared)))
        (let ((magit-commit-ask-to-stage nil))
          (magit-commit-create (list "--edit" (concat "--message=" (alist-get 'message prepared))))))
       ((alist-get 'reason prepared) (message "%s" (alist-get 'reason prepared)))))))
(defun magit-auto-review-owner--association-result (view &optional batch-id)
  "Display VIEW with a visible summary of saved associations for BATCH-ID."
  (magit-auto-review-owner--accept view)
  (let ((batches (cl-remove-if-not (lambda (b) (or (not batch-id) (equal (alist-get 'id b) batch-id)))
                                  (alist-get 'batches view)))
        items commits)
    (dolist (batch batches)
      (dolist (association (alist-get 'associations batch))
        (when (alist-get 'commits (cdr association)) (push (format "%s" (car association)) items)))
      (setq commits (append commits (magit-auto-review-owner--linked-commits batch))))
    (let ((summary (if commits
                       (format "Saved commit associations: %d feedback item(s)%s" (length (delete-dups items))
                               (magit-auto-review-owner--commit-label (delete-dups commits)))
                     "No matching commit associations; inspect the commits or use C-u a for an explicit association.")))
      (setq header-line-format (concat " " summary))
      (when commits
        (setq summary (concat summary " · "
                              (string-join (mapcar #'magit-auto-review-owner--next-step
                                                  (cl-remove-if-not #'magit-auto-review-owner--linked-commits batches)) " "))
              header-line-format (concat " " summary)))
      (magit-auto-review-owner--progress summary)
      (message "%s" summary))))

(defun magit-auto-review-owner-associate (explicit)
  "Detect exact commits; with EXPLICIT prefix, associate chosen commits."
  (interactive "P")
  (let ((request (magit-auto-review-owner--request "owner-associate")))
    (when explicit
      (let* ((id (magit-auto-review-owner--batch-id))
             (batch (cl-find id (alist-get 'batches magit-auto-review-owner--view) :key (lambda (b) (alist-get 'id b)) :test #'equal))
             (choices (mapcar (lambda (o) (alist-get 'item o))
                             (cl-remove-if-not (lambda (o) (equal (alist-get 'status o) "fixed"))
                                               (alist-get 'outcomes (alist-get 'review batch)))))
             (items (completing-read-multiple "Feedback to associate (empty = all verified fixes): " choices nil t)))
        (setf (alist-get 'batch request) id
              (alist-get 'items request) (vconcat (or items choices))
              (alist-get 'commits request) (vconcat (split-string (read-string "Fix commit SHA(s), separated by spaces: ") " +" t)))))
    (magit-auto-review-owner--start request
      (lambda (view) (magit-auto-review-owner--association-result view (alist-get 'batch request))))))
(defun magit-auto-review-owner--finishable-replies (replies status)
  "Find commit-linked replies whose original open thread still matches."
  (cl-loop for reply in replies
           for item = (magit-auto-review-owner--feedback (alist-get 'source reply))
           for target = (alist-get 'target reply)
           when (and (equal (alist-get 'status reply) status)
                     (alist-get 'commits reply)
                     (not (alist-get 'needs_attention reply))
                     (or (equal status "staged") (alist-get 'receipt reply))
                     (equal (alist-get 'kind item) "thread")
                     (equal (alist-get 'kind target) "reply")
                     (alist-get 'root_id target)
                     (equal (alist-get 'root_id target) (alist-get 'root_id item))
                     (alist-get 'fingerprint reply)
                     (equal (alist-get 'fingerprint reply) (alist-get 'fingerprint item))
                     (magit-auto-review--true-p (alist-get 'can_resolve item))
                     (not (magit-auto-review--true-p (alist-get 'is_resolved item)))
                     (not (magit-auto-review--true-p (alist-get 'missing item)))
                     (not (cl-some (lambda (other)
                                     (and (equal (alist-get 'source other) (alist-get 'source reply))
                                          (not (member (alist-get 'status other) (list "published" status)))))
                                   (alist-get 'replies magit-auto-review-owner--view))))
           collect reply))

(defun magit-auto-review-owner--resolve-published (confirmed)
  "Resolve the exact CONFIRMED replies' eligible threads in sequence."
  (let* ((eligible (magit-auto-review-owner--finishable-replies
                    (alist-get 'replies magit-auto-review-owner--view) "published"))
         (reply (cl-find-if (lambda (r)
                              (let ((old (cl-find (alist-get 'id r) confirmed
                                                  :key (lambda (v) (alist-get 'id v)) :test #'equal)))
                                (and old (equal (alist-get 'fingerprint old) (alist-get 'fingerprint r))
                                     (equal (alist-get 'source old) (alist-get 'source r)))))
                            eligible)))
    (if (not reply)
        (when confirmed
          (message "Review the remaining threads in Owner. Their state changed after confirmation."))
      (let ((key (alist-get 'source reply)))
        (magit-auto-review-owner--start
         (magit-auto-review-owner--request "owner-thread-state" `(item . ,key) '(resolved . t))
         (lambda (view)
           (magit-auto-review-owner--accept view)
           (magit-auto-review-owner--resolve-published
            (cl-remove key confirmed :key (lambda (r) (alist-get 'source r)) :test #'equal))))))))

(defun magit-auto-review-owner--thread-list (replies)
  "Identify the exact threads in a resolution confirmation."
  (string-join (delete-dups (mapcar (lambda (r) (format "#%s" (alist-get 'root_id (alist-get 'target r)))) replies)) ", "))

(defun magit-auto-review-owner-publish ()
  "Publish staged replies or resolve threads with published fix replies."
  (interactive)
  (let* ((replies (alist-get 'replies magit-auto-review-owner--view))
         (pending (magit-auto-review-owner--finishable-replies replies "published")))
    (if (and pending (not (cl-find "staged" replies :key (lambda (r) (alist-get 'status r)) :test #'equal)))
        (when (yes-or-no-p (format "Resolve the published fix threads %s on %s? "
                                   (magit-auto-review-owner--thread-list pending) (magit-auto-review--forge-label)))
          (magit-auto-review-owner--resolve-published pending))
      (magit-auto-review-owner--preview-publication))))

(defun magit-auto-review-owner--preview-publication ()
  "Preview and confirm the staged publication."
  (magit-auto-review-owner--start
   (magit-auto-review-owner--request "owner-prepare")
   (lambda (result)
     (magit-auto-review-owner--accept (alist-get 'owner result))
     (let ((origin (current-buffer)))
       (with-current-buffer (get-buffer-create "*Owner publication preview*")
         (let ((inhibit-read-only t))
           (erase-buffer)
           (if-let ((preview (alist-get 'preview result)))
               (dolist (row (alist-get 'operations preview))
                 (insert (format "Destination: %s\nDiscussion: %s · root note: %s\n%s%s\n\n"
                                 (alist-get 'url (alist-get 'destination row))
                                 (alist-get 'discussion_id (alist-get 'destination row))
                                 (alist-get 'root_id (alist-get 'destination row))
                                 (if (magit-auto-review--true-p (alist-get 'creates_thread row))
                                     "Replying creates a native thread from this comment.\n" "")
                                 (alist-get 'body row))))
             (dolist (reply (alist-get 'replies result))
               (insert (format "Destination: %s\n%s\n\n" (alist-get 'source reply) (alist-get 'body reply)))))
           (dolist (r (with-current-buffer origin
                        (magit-auto-review-owner--finishable-replies (alist-get 'replies result) "staged")))
             (insert (format "Eligible for resolution: %s\n"
                             (alist-get 'url (with-current-buffer origin
                                               (magit-auto-review-owner--feedback (alist-get 'source r)))))))
           (special-mode)
           (magit-auto-review--copy-identity origin))
         (display-buffer (current-buffer)))
       (with-current-buffer origin
         (let* ((replies (alist-get 'replies result))
                (threads (magit-auto-review-owner--finishable-replies replies "staged"))
                (choice (if threads
                            (car (read-multiple-choice
                                  (format "Publish %d replies to %s and resolve threads %s?"
                                          (length replies) (magit-auto-review--forge-label)
                                          (magit-auto-review-owner--thread-list threads))
                                  ;; Keep the lowercase keys separate from the labels so
                                  ;; read-multiple-choice displays their actual case.
                                  '((?r "Resolve on publication") (?p "Publish only") (?q "Cancel"))))
                          (when (yes-or-no-p (format "Publish these %d replies to %s? "
                                                     (length replies) (magit-auto-review--forge-label))) ?p))))
           (when (memq choice '(?r ?p))
             (magit-auto-review-owner--start
              (magit-auto-review-owner--request "owner-publish" `(token . ,(alist-get 'token result)))
              (lambda (view)
                (magit-auto-review-owner--accept view)
                (when (eq choice ?r) (magit-auto-review-owner--resolve-published threads)))))))))))
(defun magit-auto-review-owner-recover () "Recover uncertain publication through read-back." (interactive)
  (magit-auto-review-owner--start (magit-auto-review-owner--request "owner-recover")))
(defun magit-auto-review-owner--thread (resolved)
  "Explicitly set thread RESOLVED state."
  (let ((keys (magit-auto-review-owner--selected 'owner-feedback)))
    (unless (= 1 (length keys)) (user-error "Choose one thread"))
    (unless (equal (alist-get 'kind (magit-auto-review-owner--feedback (car keys))) "thread")
      (user-error "Choose a review thread"))
    (when (and (magit-auto-review--gitlab-p)
               (not (magit-auto-review--true-p
                     (alist-get (if resolved 'can_resolve 'can_unresolve) (magit-auto-review-owner--feedback (car keys))))))
      (user-error "GitLab does not permit this thread action"))
    (magit-auto-review-owner--start (magit-auto-review-owner--request "owner-thread-state" `(item . ,(car keys)) `(resolved . ,(if resolved t :false))))))
(defun magit-auto-review-owner-resolve () "Resolve the selected GitHub thread." (interactive) (magit-auto-review-owner--thread t))
(defun magit-auto-review-owner-reopen () "Reopen the selected GitHub thread." (interactive) (magit-auto-review-owner--thread nil))
(defun magit-auto-review-owner-cancel () "Cancel the active owner operation." (interactive)
  (cond
   (magit-auto-review-owner--operation
    (magit-auto-review--call `((command . "cancel") (operation_id . ,magit-auto-review-owner--operation))))
   ((process-live-p magit-auto-review-owner--process)
    (signal-process magit-auto-review-owner--process 'SIGTERM))
   (t (user-error "No owner operation is running"))))
(defun magit-auto-review-owner-trust () "Inspect and explicitly authorize changed agent configuration." (interactive)
  (unless magit-auto-review-owner--trust (user-error "No agent-configuration trust request"))
  (let ((patch magit-auto-review-owner--trust-diff)
        (paths magit-auto-review-owner--trust-paths))
    (with-current-buffer (get-buffer-create "*Owner agent configuration*")
      (let ((inhibit-read-only t))
        (erase-buffer) (insert "Changed configuration: " (string-join paths ", ") "\n\n" (or patch ""))
        (diff-mode) (view-mode 1))
      (display-buffer (current-buffer))))
  (magit-auto-review-owner-confirm-trust))

(defun magit-auto-review-owner-confirm-trust () "Authorize the pending trust token and resume its exact batch." (interactive)
  (unless magit-auto-review-owner--trust (user-error "No pending agent-configuration trust request"))
  (when (yes-or-no-p "Trust the changed agent configuration inspected in the owner worktree? ")
    (magit-auto-review-owner--resume `(trusted_snapshot . ,magit-auto-review-owner--trust))))
(defun magit-auto-review-owner-log () "Show owner process activity." (interactive)
  (let ((origin (current-buffer))
        (name (format "*%s Owner progress*" (magit-auto-review--change-label))))
    (if-let ((attempt (magit-auto-review-owner--at 'owner-attempt)))
        (find-file-read-only (expand-file-name "events.jsonl" (oref attempt value)))
      (pop-to-buffer (get-buffer-create name)) (special-mode))
    (magit-auto-review--copy-identity origin)))
(defun magit-auto-review-owner-browse () "Open the selected feedback, receipt, or PR." (interactive)
  (let* ((section (magit-auto-review-owner--at 'owner-feedback))
         (reply-section (magit-auto-review-owner--at 'owner-reply))
         (item (and section (magit-auto-review-owner--feedback (oref section value))))
         (reply (and reply-section (magit-auto-review-owner--reply (oref reply-section value)))))
    (browse-url (or (alist-get 'html_url (alist-get 'receipt reply))
                    (alist-get 'url item) (alist-get 'url (car (alist-get 'comments item)))
                    (alist-get 'url magit-auto-review-owner--view)))))

(defun magit-auto-review-owner--choice-text (choice &optional saved)
  "Return CHOICE (provider, model, effort) as text.
SAVED selects the wording of a saved batch."
  (format (if saved "%s / %s (%s)" "%s / %s / %s")
          (alist-get 'provider choice) (alist-get 'model choice) (alist-get 'effort choice)))

(defun magit-auto-review-owner--settings-lines (settings &optional saved)
  "Return display lines for Owner SETTINGS.
Show the fix and task-check roles, then the final reviewer slots and the
synthesis of the shared review engine.  SETTINGS should be an effective
configuration, so a legacy session shows what will actually run.  SAVED selects
the wording of a saved batch's frozen settings."
  (let (lines)
    (dolist (role '(fix review))
      (when-let ((choice (alist-get role settings)))
        (let ((choice-text (magit-auto-review-owner--choice-text choice saved)))
          (push (if saved
                    (format "Saved %s settings: %s" (if (eq role 'fix) "fix" "task-check") choice-text)
                  (format "%s: %s" (if (eq role 'fix) "Fix" "Task check") choice-text))
                lines))))
    (when-let ((final (alist-get 'final_review settings)))
      (dolist (slot (alist-get 'reviewer_slots final))
        (push (format (if saved "Saved final review %s settings: %s" "Final review %s: %s")
                      (or (alist-get 'id slot) "reviewer") (magit-auto-review-owner--choice-text slot saved))
              lines))
      (when-let ((synthesis (alist-get 'synthesis final)))
        (push (format (if saved "Saved final review synthesis settings: %s (%s checks)" "Final review synthesis: %s (%s checks)")
                      (magit-auto-review-owner--choice-text synthesis saved) (or (alist-get 'synthesis_tests final) "focused"))
              lines)))
    (nreverse lines)))

(defun magit-auto-review-owner--settings-payload (settings)
  "Return a copy of SETTINGS that `json-serialize' encodes without loss.
Decoded arrays are lists, which would serialize as objects.  The final-review
reviewer slots must be a vector so settings saves keep final_review intact."
  (let* ((copy (copy-tree settings))
         (final (alist-get 'final_review copy)))
    (when final
      (setf (alist-get 'reviewer_slots final)
            (vconcat (alist-get 'reviewer_slots final)))
      (setf (alist-get 'final_review copy) final))
    copy))

(defun magit-auto-review-owner-setup ()
  "Edit all Owner settings locally, then Save or Cancel."
  (interactive)
  (require 'magit-auto-review-owner-settings)
  (magit-auto-review-owner-settings-open))

(defun magit-auto-review-owner-configure (role)
  "Open unified configuration, focused on ROLE."
  (magit-auto-review-owner-setup)
  (magit-auto-review--choice-open (intern (concat role "_provider"))))
(defun magit-auto-review-owner-configure-fix () "Configure fix settings." (interactive) (magit-auto-review-owner-configure "fix"))
(defun magit-auto-review-owner-configure-review () "Configure task-check settings." (interactive) (magit-auto-review-owner-configure "review"))

(defun magit-auto-review-owner--menu-actions ()
  "Return actions applicable to the selected feedback, fix, or reply."
  (let* ((batch (magit-auto-review-owner--batch-at-point))
         (keys (condition-case nil (magit-auto-review-owner--selected 'owner-feedback) (user-error nil)))
         (items (mapcar #'magit-auto-review-owner--feedback keys))
         (reply-ids (condition-case nil (magit-auto-review-owner--selected 'owner-reply) (user-error nil)))
         (replies (mapcar #'magit-auto-review-owner--reply reply-ids))
         (handling (magit-auto-review-owner--handling-keys))
         (ready (and (equal (alist-get 'status batch) "ready")
                     (not (magit-auto-review--true-p (alist-get 'discussion_stale batch)))))
         (handled (and batch (magit-auto-review-owner--batch-handled-p batch)))
         (progress (alist-get 'commit_progress batch))
         (unit (or (magit-auto-review-owner--commit-unit-at-point)
                   (and (= (length items) 1)
                        (cl-find-if (lambda (value) (member (alist-get 'key (car items)) (alist-get 'items value)))
                                    (alist-get 'units (alist-get 'commit_plan batch))))))
         (unit-committed (and unit (cl-find (alist-get 'id unit) (alist-get 'units progress)
                                           :key (lambda (entry) (format "%s" (car entry))) :test #'equal)))
         (running (process-live-p magit-auto-review-owner--process))
         actions)
    (cl-labels ((offer (condition key label command) (when condition (push (list key label command) actions))))
      (offer running "K" "Cancel running operation" #'magit-auto-review-owner-cancel)
      (unless running
        (offer (and handling (cl-some (lambda (key) (not (equal (alist-get 'triage (magit-auto-review-owner--feedback key)) "handled"))) handling))
               "h" "Finish locally (mark handled)" #'magit-auto-review-owner-handled)
        (offer (and items (not ready) (cl-some (lambda (i) (magit-auto-review--true-p (alist-get 'actionable i))) items))
               "f" "Fix/review (C-u: commit and stage replies)" #'magit-auto-review-owner-fix)
        (offer (and items (not ready)) "V" "Verify existing code" #'magit-auto-review-owner-verify)
        (offer (and items (cl-some (lambda (i) (not (member (alist-get 'triage i) '("handled" "deferred")))) items))
               "k" "Defer feedback" #'magit-auto-review-owner-defer)
        (offer (and items (cl-some (lambda (i) (member (alist-get 'triage i) '("handled" "deferred" "available"))) items))
               "U" "Return feedback to Attention" #'magit-auto-review-owner-restore)
        (offer (and (= (length items) 1) (not (member (alist-get 'kind (car items)) '("local_review" "issue_plan")))
                    (or (not (magit-auto-review--gitlab-p)) (magit-auto-review--true-p (alist-get 'can_reply (car items)))))
               "c" "Compose a GitHub reply" #'magit-auto-review-owner-compose)
        (offer (or (cl-some (lambda (i) (magit-auto-review--true-p (alist-get 'unread i))) items)
                   (and (magit-auto-review-owner--at 'owner-reply)
                        (cl-some (lambda (r) (alist-get 'needs_attention r)) replies)))
               "i" "Acknowledge inspected context" #'magit-auto-review-owner-acknowledge)
        (when (and (= (length items) 1) (equal (alist-get 'kind (car items)) "thread"))
          (offer (and (not (magit-auto-review--true-p (alist-get 'is_resolved (car items))))
                      (magit-auto-review--true-p (alist-get 'can_resolve (car items))))
                 "x" "Resolve this GitHub thread" #'magit-auto-review-owner-resolve)
          (offer (and (magit-auto-review--true-p (alist-get 'is_resolved (car items)))
                      (magit-auto-review--true-p (alist-get 'can_unresolve (car items))))
                 "X" "Reopen this GitHub thread" #'magit-auto-review-owner-reopen))
        (offer (and (not batch) (magit-auto-review-owner--group-resumes))
               "r" "Resume an existing fix" #'magit-auto-review-owner-resume)
        (when (and batch (not ready) (not handled) (not (alist-get 'superseded_by batch)))
          (offer t "r" "Resume fix" #'magit-auto-review-owner-resume)
          (offer t "A" "Adopt inspected edits and reverify" #'magit-auto-review-owner-adopt)
          (offer t "p" "Replan unfinished work" #'magit-auto-review-owner-replan)
          (offer (magit-auto-review-owner--at 'owner-task) "S" "Skip this task and resume" #'magit-auto-review-owner-skip))
        (when (and ready (or (magit-auto-review-owner--auto-pending-p batch)
                             (and (not (alist-get 'commit_match batch)) (not (magit-auto-review-owner--linked-commits batch)))))
          (offer t "r" "Resume completion (C-u: choose mode)" #'magit-auto-review-owner-resume))
        (offer (and batch ready (not handled) (not (magit-auto-review-owner--linked-commits batch)))
               "a" "Link the fix commit" #'magit-auto-review-owner-associate)
        (offer (and (= (length replies) 1) (not (equal (alist-get 'status (car replies)) "published")))
               "e" "Edit reply" #'magit-auto-review-owner-edit)
        (offer (or (and replies (cl-every (lambda (r) (equal (alist-get 'status r) "unstaged")) replies))
                   (and (equal (and-let* ((group (magit-auto-review-owner--at 'owner-group)))
                                 (oref group value)) "own")
                        (magit-auto-review-owner--drafts-for-feedback keys)))
               "s" "Stage replies" #'magit-auto-review-owner-stage)
        (offer (and replies (cl-every (lambda (r) (equal (alist-get 'status r) "staged")) replies))
               "u" "Unstage replies" #'magit-auto-review-owner-unstage)
        (offer (cl-some (lambda (r) (equal (alist-get 'status r) "staged")) replies)
               "P" "Preview and publish staged replies" #'magit-auto-review-owner-publish)
        (offer magit-auto-review-owner--trust "T" "Inspect changed agent configuration" #'magit-auto-review-owner-trust))
      (offer batch "d" "Inspect fix diff" #'magit-auto-review-owner-diff)
      (offer (and (alist-get 'worktree magit-auto-review-owner--view) (or batch running))
             "m" (if (and ready (not handled)
                          (if progress
                              (and (member (alist-get 'status progress) '("unstarted" "partial")) (not unit-committed))
                            (and (not (alist-get 'commit_match batch)) (not (magit-auto-review-owner--linked-commits batch)))))
                     "Prepare commit in Magit" "Inspect worktree in Magit") #'magit-auto-review-owner-magit)
      (offer (or batch running) "L" "Progress / selected attempt log" #'magit-auto-review-owner-log)
      (unless (or items batch replies running)
        (offer t "G" "Fetch GitHub feedback" #'magit-auto-review-owner-fetch)
        (offer t "R" "Provider settings" #'magit-auto-review-owner-setup)
        (offer (magit-auto-review--supports-p "pull-requests") "B" "Pull requests" #'magit-auto-review-pull-requests)
        (offer t "M" "Select toolkit" #'magit-auto-review-select-toolkit)))
    (mapcar (lambda (action)
              (setf (nth 1 action) (string-replace "GitHub" (magit-auto-review--forge-label) (nth 1 action)))
              action)
            (cl-remove-if
             (lambda (action)
               (and (not (magit-auto-review-owner--fixing-p))
                    (memq (nth 2 action) '(magit-auto-review-owner-fix magit-auto-review-owner-verify
                      magit-auto-review-owner-resume magit-auto-review-owner-adopt magit-auto-review-owner-replan
                      magit-auto-review-owner-skip magit-auto-review-owner-associate))))
             (nreverse actions)))))

(defun magit-auto-review-owner--context-help (_children)
  "Explain the selected workflow state above its contextual actions."
  (transient-parse-suffixes
   'magit-auto-review-owner-menu
   (list (if-let ((batch (magit-auto-review-owner--batch-at-point)))
             (magit-auto-review-owner--next-step batch)
           "Actions apply to the selected item or group. + shows the complete command reference."))))

(defun magit-auto-review-owner--context-actions (_children)
  "Build the contextual owner actions."
  (transient-parse-suffixes 'magit-auto-review-owner-menu (magit-auto-review-owner--menu-actions)))

(transient-define-prefix magit-auto-review-owner-menu ()
  "Show the next step and commands relevant to the current selection."
  [:class transient-column :setup-children magit-auto-review-owner--context-help]
  [["Selected item" :class transient-column :setup-children magit-auto-review-owner--context-actions]
   ["Navigation"
    ("Y" "Verification environment" magit-auto-review-environment-menu :if magit-auto-review-environment-available-p)
    ("J" "Execution report" magit-auto-review-owner-report-menu)
    ("w" "Open checkout" magit-auto-review-owner-open-checkout)
    ("g" "Reload / check local commits" magit-auto-review-owner-refresh)
    ("+" "All commands…" magit-auto-review-owner-all-menu)
    ("q" "Close" transient-quit-one)]])

(transient-define-prefix magit-auto-review-owner-all-menu ()
  "Complete owner command reference; individual commands check their targets."
  [["Feedback"
    ("f" "Fix/review (C-u: commit and stage replies)" magit-auto-review-owner-fix :if magit-auto-review-owner--fixing-p)
    ("V" "Verify existing fix" magit-auto-review-owner-verify :if magit-auto-review-owner--fixing-p)
    ("c" "Compose reply" magit-auto-review-owner-compose)
    ("i" "Acknowledge inspected context" magit-auto-review-owner-acknowledge)
    ("h" "Mark handled locally" magit-auto-review-owner-handled)
    ("k" "Defer" magit-auto-review-owner-defer)
    ("U" "Restore deferred" magit-auto-review-owner-restore)
    ("x" "Resolve thread" magit-auto-review-owner-resolve)
    ("X" "Reopen thread" magit-auto-review-owner-reopen)]
   ["Fixes"
    ("R" "Provider settings" magit-auto-review-owner-setup)
    ("r" "Resume batch" magit-auto-review-owner-resume :if magit-auto-review-owner--fixing-p)
    ("A" "Adopt manual changes / reverify" magit-auto-review-owner-adopt :if magit-auto-review-owner--fixing-p)
    ("p" "Replan unfinished tasks" magit-auto-review-owner-replan :if magit-auto-review-owner--fixing-p)
    ("S" "Skip task / resume" magit-auto-review-owner-skip :if magit-auto-review-owner--fixing-p)
    ("d" "Task/batch diff" magit-auto-review-owner-diff)
    ("m" "Prepare commit in Magit (prefix: inspect)" magit-auto-review-owner-magit :if magit-auto-review-owner--fixing-p)
    ("a" "Associate commits (prefix: explicit)" magit-auto-review-owner-associate :if magit-auto-review-owner--fixing-p)]
   ["Replies"
    ("e" "Edit reply" magit-auto-review-owner-edit)
    ("s" "Stage" magit-auto-review-owner-stage)
    ("u" "Unstage" magit-auto-review-owner-unstage)
    ("P" "Publish replies / finish threads" magit-auto-review-owner-publish)
    ("O" "Recover uncertain publication" magit-auto-review-owner-recover)]
   ["Navigation"
    ("Y" "Verification environment" magit-auto-review-environment-menu :if magit-auto-review-environment-available-p)
    ("J" "Execution report" magit-auto-review-owner-report-menu)
    ("w" "Open checkout" magit-auto-review-owner-open-checkout)
    ("g" "Reload / check local commits" magit-auto-review-owner-refresh)
    ("G" (lambda () (concat "Fetch " (magit-auto-review--forge-label))) magit-auto-review-owner-fetch)
    ("Z" "Branch sync" magit-auto-review-branch-sync :if (lambda () (not (magit-auto-review--gitlab-p))))
    ("M" "Select toolkit" magit-auto-review-select-toolkit)
    ("K" "Cancel operation" magit-auto-review-owner-cancel)
    ("L" "Progress" magit-auto-review-owner-log)
    ("b" (lambda () (concat "Open on " (magit-auto-review--forge-label))) magit-auto-review-owner-browse)
    ("q" "Close" transient-quit-one)]])

(provide 'magit-auto-review-owner)
;;; magit-auto-review-owner.el ends here
