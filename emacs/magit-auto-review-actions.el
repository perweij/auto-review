;;; magit-auto-review-actions.el --- Review actions and Transients -*- lexical-binding: t; -*-

;; SPDX-License-Identifier: GPL-3.0-or-later

;;; Commentary:
;; Network/model operations are explicit; a completed replacement never steals
;; the current buffer.  Placement selection uses actual code and conversations.

;;; Code:
(require 'magit-auto-review)
(require 'magit-auto-review-setup)
(require 'magit-auto-review-conversations)
(require 'magit-auto-review-pulls)
(require 'magit-auto-review-issues)

(declare-function magit-auto-review-owner-show-import "magit-auto-review-owner" (result directory))

(declare-function magit-auto-review-owner--accept "magit-auto-review-owner" (view))
(declare-function magit-auto-review-owner--start "magit-auto-review-owner" (request &optional callback))
(declare-function magit-auto-review-owner--request "magit-auto-review-owner" (command &rest fields))
(declare-function magit-auto-review-owner--batch-at-point "magit-auto-review-owner" ())
(defvar-local magit-auto-review--checkout-event nil)

(defun magit-auto-review-execution-report ()
  "Open the displayed generation's local execution report."
  (interactive)
  (let ((result (magit-auto-review--call (magit-auto-review--request "review-report"))))
    (find-file (alist-get 'report_path result))))

(defun magit-auto-review-publish-execution-report ()
  "Explicitly publish an execution snapshot for the displayed generation."
  (interactive)
  (let ((result (magit-auto-review--call (magit-auto-review--request "review-publish-report"))))
    (magit-auto-review-refresh)
    (message "Execution report: %s" (alist-get 'report_url result))))

(transient-define-prefix magit-auto-review-execution-report-menu ()
  "Execution report for the displayed generation."
  [[:description (lambda () (magit-auto-review--report-label (alist-get 'execution_report magit-auto-review--review) "Reviewer"))
    ("o" "Open local report" magit-auto-review-execution-report)
    ("p" (lambda () (concat "Publish snapshot to " (magit-auto-review--change-label))) magit-auto-review-publish-execution-report)]])

(defun magit-auto-review-open-checkout ()
  "Open the displayed review's retained checkout in Dired."
  (interactive)
  (magit-auto-review--open-checkout
   "review" (or magit-auto-review--session (alist-get 'session magit-auto-review--checkout-event))
   (or magit-auto-review--generation (alist-get 'generation magit-auto-review--checkout-event))))

(defun magit-auto-review-send-to-owner ()
  "Send saved comments at point or selected headings to Owner for fixing."
  (interactive)
  (unless (magit-auto-review--owner-handoff-p)
    (user-error "Owner fixing requires an open same-project MR; refresh or open Owner for conversations"))
  (magit-auto-review--require-current-draft)
  (when (magit-auto-review--can-leave)
    (magit-auto-review--editable)
    (let* ((ids (magit-auto-review--selected-ids))
           (directory default-directory))
      (unless ids (user-error "Select a finding, status group, or sibling headings"))
      (let ((result (magit-auto-review--call
                     (magit-auto-review--request "owner-import" `(comments . ,(vconcat ids))
                                                `(defaults . ,(magit-auto-review--default-settings))))))
        (require 'magit-auto-review-owner)
        (magit-auto-review-owner-show-import result directory)))))

(defun magit-auto-review--start (request callback)
  "Run explicit REQUEST asynchronously and deliver CALLBACK in this buffer."
  (when (process-live-p magit-auto-review--process) (user-error "An operation is already running; use the log or cancel command"))
  (setq magit-auto-review--progress "Starting" magit-auto-review--operation nil
        magit-auto-review--frontend-log-context
        (list magit-auto-review--session
              (alist-get 'operation_id (alist-get 'automation magit-auto-review--review))))
  (magit-auto-review--header)
  (setq magit-auto-review--process
        (magit-auto-review--async
         request
         (lambda (event)
           (when (alist-get 'checkout event) (setq magit-auto-review--checkout-event event))
           (when (alist-get 'operation_id event) (setq magit-auto-review--operation (alist-get 'operation_id event)))
           (setq magit-auto-review--progress (or (alist-get 'message event) "Running"))
           (with-current-buffer (get-buffer-create "*Auto-review progress*")
             (let ((inhibit-read-only t))
               (goto-char (point-max))
               (insert (or (alist-get 'message event) "Operation started") "\n")
               (when (alist-get 'log_path event)
                 (insert "Saved log: " (alist-get 'log_path event) "\n"))))
           (magit-auto-review--header))
         (lambda (result)
           (setq magit-auto-review--process nil magit-auto-review--operation nil magit-auto-review--progress nil)
           (funcall callback result)
           (magit-auto-review--header))
         (lambda (error)
           (setq magit-auto-review--process nil magit-auto-review--operation nil
                 magit-auto-review--progress (magit-auto-review--error-message error))
           (with-current-buffer (get-buffer-create "*Auto-review progress*")
             (let ((inhibit-read-only t))
               (goto-char (point-max))
               (insert "Error: " (magit-auto-review--error-message error) "\n")))
           (magit-auto-review--header)
           (message "%s (L opens the operation log)" (magit-auto-review--error-message error))))))

(defun magit-auto-review--launch-review (settings &optional trusted-snapshot catalogs)
  "Start using frozen SETTINGS, optional TRUSTED-SNAPSHOT and CATALOGS."
  (setq magit-auto-review--followup-request nil)
  (setq magit-auto-review--run-settings (copy-tree settings))
  (magit-auto-review--start
   (append (unless magit-auto-review--session (magit-auto-review--identity)) (if magit-auto-review--session (magit-auto-review--request "run")
             `((command . "run") (pr . ,magit-auto-review--target) (cwd . ,default-directory)
               (repository . ,magit-auto-review--repository)))
           settings
           (when catalogs `((catalogs . ,catalogs)))
           (when trusted-snapshot `((trusted_snapshot . ,trusted-snapshot))))
   (lambda (result)
     (magit-auto-review--analysis-completed result)
     (if magit-auto-review--session
         (setq magit-auto-review--new-ready
               (not (equal magit-auto-review--generation (alist-get 'generation result))))
       (let ((session (car (alist-get 'sessions result))))
         (setq magit-auto-review--session (alist-get 'session session)
               magit-auto-review--new-ready (not (eq (alist-get 'new_review_ready result) :false)))))
     (magit-auto-review--notify
      (cond
       ((eq (alist-get 'new_review_ready result) :false)
        "Review paused; saved work is retained. L shows the reason; R resumes the analysis.")
       (magit-auto-review--new-ready
          (if magit-auto-review--history-view
              "Review completed. N opens the latest results; this history view stays unchanged."
            "Review completed. g or N opens the latest results; previous drafts remain in h (history)."))
       (t "Review completed; this saved generation remains current."))))))

(defun magit-auto-review--log-review-link (session)
  "Link the shared progress log to the dashboard for SESSION."
  (let ((origin (current-buffer))
        (directory default-directory)
        (repository magit-auto-review--repository)
        (number magit-auto-review--target)
        (project magit-auto-review--project))
    (with-current-buffer (get-buffer-create "*Auto-review progress*")
      (let ((inhibit-read-only t))
        (goto-char (point-max))
        (insert-text-button
         (format "Open review %s #%s" repository number) 'follow-link t
         'action (lambda (_)
                   (if (and (buffer-live-p origin)
                            (equal (buffer-local-value 'magit-auto-review--session origin) session))
                       (pop-to-buffer origin)
                     (magit-auto-review--open-review-pr
                      directory number repository nil
                      `((session . ,session) (forge_project . ,project))))))
        (insert "\n")))))

(defun magit-auto-review--launch-automatic-review (settings catalogs)
  "Run the shared automatic controller with explicit SETTINGS and CATALOGS."
  (setq magit-auto-review--run-settings nil magit-auto-review--followup-request nil)
  (magit-auto-review--start
   (append (unless magit-auto-review--session (magit-auto-review--identity)) (if magit-auto-review--session (magit-auto-review--request "automatic-review")
             `((command . "automatic-review") (pr . ,magit-auto-review--target)
               (cwd . ,default-directory) (repository . ,magit-auto-review--repository)))
           settings `((catalogs . ,catalogs)))
   (lambda (result)
     (when (alist-get 'session result)
       (setq magit-auto-review--session (alist-get 'session result)
             magit-auto-review--new-ready t)
       (unless (or magit-auto-review--editor magit-auto-review--history-view)
         (magit-auto-review-refresh)))
     (magit-auto-review--notify
      (format "Automatic review %s: %s%s" (alist-get 'outcome result) (alist-get 'reason result)
              (if (alist-get 'guidance result) (concat " " (alist-get 'guidance result)) "")))
     (when-let ((session (alist-get 'session result)))
       (magit-auto-review--log-review-link session)))))

(defun magit-auto-review--analysis-completed (result)
  "Retire trust requests consumed by a successful analysis RESULT."
  (setq magit-auto-review--run-settings nil magit-auto-review--followup-request nil)
  (when (and (equal (alist-get 'status result) "complete")
             (not magit-auto-review--history-view)
             (not (magit-auto-review--true-p (alist-get 'historical magit-auto-review--review))))
    (when (alist-get 'automation magit-auto-review--review)
      (setf (alist-get 'superseded (alist-get 'automation magit-auto-review--review)) t
            (alist-get 'pending (alist-get 'analysis magit-auto-review--review)) nil)
      (when (equal magit-auto-review--generation (alist-get 'generation result))
        (setf (alist-get 'status (alist-get 'displayed (alist-get 'analysis magit-auto-review--review))) "complete"))
      (unless magit-auto-review--editor (magit-auto-review--render)))))

(defun magit-auto-review-trust-config ()
  "Confirm the exact agent-configuration snapshot reported by the backend."
  (interactive)
  (let ((buffer (get-buffer "*Auto-review progress*")) data)
    ;; A review or follow-up retry launched in this buffer can have a newer
    ;; snapshot than the historical CLI outcome.  Otherwise use the saved outcome.
    (when (and buffer (or magit-auto-review--run-settings
                          magit-auto-review--followup-request))
      (with-current-buffer buffer
        (save-excursion
          (goto-char (point-max))
          (when (re-search-backward "^{.*\"confirmation_required\".*}$" nil t)
            (setq data (magit-auto-review--json (match-string-no-properties 0)))))))
    (unless data
      (when-let ((run (alist-get 'automation magit-auto-review--review)))
        (when (and (not (magit-auto-review--true-p (alist-get 'superseded run)))
                   (not magit-auto-review--history-view)
                   (not (magit-auto-review--true-p (alist-get 'historical magit-auto-review--review)))
                   (equal (alist-get 'error_code run) "confirmation_required"))
          (setq data `((snapshot . ,(alist-get 'trusted_snapshot run))
                       (paths . ,(string-join (alist-get 'agent_config_paths run) "\n")))))))
    (unless data (user-error "No agent-configuration confirmation is pending; inspect L for the actual failure"))
    (when (yes-or-no-p (format "Trust agent configuration at %s?\n%s" (alist-get 'snapshot data) (alist-get 'paths data)))
      (if magit-auto-review--followup-request
          (let ((request (copy-tree magit-auto-review--followup-request)))
            (setf (alist-get 'trusted_snapshot request) (alist-get 'snapshot data))
            (magit-auto-review--launch-followup request))
        (unless magit-auto-review--run-settings
          (setq magit-auto-review--run-settings
                (magit-auto-review--normalize-setup-arrays
                 (alist-get 'settings (magit-auto-review--call
                                       `((command . "settings") (session . ,magit-auto-review--session)))))))
        (magit-auto-review--launch-review magit-auto-review--run-settings (alist-get 'snapshot data))))))

(defun magit-auto-review-cancel-operation ()
  "Cancel only this buffer's owned backend operation, preserving saved work."
  (interactive)
  (unless magit-auto-review--operation (user-error "No cancellable model operation is running"))
  (magit-auto-review--call `((command . "cancel") (operation_id . ,magit-auto-review--operation)))
  (setq magit-auto-review--progress "Stopping operation")
  (magit-auto-review--header))

(defun magit-auto-review-log ()
  "Show operation and publication feedback; q returns to the review."
  (interactive)
  (let* ((operation (alist-get 'operation_id (alist-get 'automation magit-auto-review--review)))
         (result (when (and operation
                            (not (process-live-p magit-auto-review--process))
                            (not (equal magit-auto-review--frontend-log-context
                                        (list magit-auto-review--session operation))))
                   (condition-case error
                       (magit-auto-review--call (magit-auto-review--request "review-log" `(operation_id . ,operation)))
                     (error
                      (message "%s; showing frontend progress" (magit-auto-review--error-message error))
                      nil)))))
    (if result
        (progn
          (pop-to-buffer (get-buffer-create "*Auto-review saved log*"))
          (let ((inhibit-read-only t))
            (erase-buffer)
            (insert (alist-get 'text result)))
          (special-mode)
          (goto-char (point-max)))
      (magit-auto-review--show-progress-log))))

(defun magit-auto-review--show-progress-log ()
  "Show frontend operation feedback at the end of the progress buffer."
  (pop-to-buffer (get-buffer-create "*Auto-review progress*"))
  (special-mode)
  (goto-char (point-max)))

(defun magit-auto-review-switch-current ()
  "Explicitly switch to the latest completed generation after resolving edits."
  (interactive)
  (unless (or magit-auto-review--new-ready magit-auto-review--history-view)
    (user-error "This is already the completed review; P publishes staged comments"))
  (when (magit-auto-review--can-leave)
    (magit-auto-review-refresh t)))

(defun magit-auto-review-refresh-github ()
  "Explicitly refresh GitHub context, with no model calls or rematching."
  (interactive)
  (when (magit-auto-review--can-leave)
    (magit-auto-review--editable)
    (magit-auto-review--start (magit-auto-review--request "refresh")
                            (lambda (result) (magit-auto-review--accept (alist-get 'review result))))))

(defun magit-auto-review-acknowledge ()
  "Acknowledge inspection of changed discussion, leaving the comment Unstaged."
  (interactive)
  (magit-auto-review--require-current-draft)
  (magit-auto-review--mutate "acknowledge" `(comment . ,(magit-auto-review--id)))
  (magit-auto-review--notify "Discussion change acknowledged; inspect placement, then s to stage"))

(defun magit-auto-review-set-verdict ()
  "Choose the overall PR verdict for the next submitted review."
  (interactive)
  (magit-auto-review--require-feature "verdicts")
  (when (magit-auto-review--can-leave)
    (magit-auto-review--editable)
    (let* ((verdicts (alist-get 'verdicts magit-auto-review--review))
           (labels '(("COMMENT" . "Comment — feedback without approval")
                     ("REQUEST_CHANGES" . "Request changes — changes needed before merging")
                     ("APPROVE" . "Approve — ready to merge")))
           (choices (cl-loop for v in verdicts
                             when (magit-auto-review--true-p (alist-get 'available v))
                             collect (cons (cdr (assoc (alist-get 'value v) labels)) (alist-get 'value v)))))
      (if (= (length choices) 1)
          (magit-auto-review--notify
           (concat "Overall verdict is Comment. "
                   (or (alist-get 'reason (cl-find-if (lambda (v) (not (magit-auto-review--true-p (alist-get 'available v)))) verdicts)) "")))
        (let* ((label (completing-read "Overall PR verdict (applies to the whole review): " choices nil t nil nil
                                       (cdr (assoc (alist-get 'verdict magit-auto-review--review) labels))))
               (value (cdr (assoc label choices))))
          (magit-auto-review--mutate "verdict" `(verdict . ,value))
          (magit-auto-review--notify (concat "Overall review verdict: " (magit-auto-review--verdict-label))))))))

(defun magit-auto-review--show-publication-preview (preview)
  "Display the backend's frozen PREVIEW without changing any draft text."
  (let ((buffer (get-buffer-create "*Auto-review publication preview*")))
    (with-current-buffer buffer
      (let ((inhibit-read-only t))
        (erase-buffer)
        (insert "Prepared GitLab publication\n\nOnly the appended tracking marker is omitted from each body.\n\n")
        (dolist (op (alist-get 'operations preview))
          (insert (format "%s · %s\n" (alist-get 'kind op)
                          (alist-get 'url (alist-get 'destination op))))
          (when (alist-get 'position op)
            (insert "Position: " (json-serialize (alist-get 'position op)) "\n"))
          (insert "\n" (alist-get 'body op) "\n\n"))
        (special-mode)
        (goto-char (point-min))))
    (display-buffer buffer '(display-buffer-pop-up-window))
    buffer))

(defun magit-auto-review-publish ()
  "Validate Staged comments, then briefly confirm counts and the chosen verdict."
  (interactive)
  (when (magit-auto-review--can-leave)
    (magit-auto-review--editable)
    (magit-auto-review--notify (format "Checking %s and preparing the staged comments for publication…" (magit-auto-review--forge-label)))
    (magit-auto-review--start
     (magit-auto-review--request "prepare")
     (lambda (result)
       (magit-auto-review--accept (alist-get 'review result))
       (if (not (magit-auto-review--true-p (alist-get 'ready result)))
           (magit-auto-review--notify (alist-get 'reason result))
         (let ((counts (alist-get 'counts result)))
           (when (and (not magit-auto-review--editor)
                      (magit-auto-review--supports-p "prepared-publication-preview"))
             (unless (alist-get 'preview result) (user-error "Backend omitted the prepared publication preview"))
             (magit-auto-review--show-publication-preview (alist-get 'preview result)))
           (when (and (not magit-auto-review--editor)
                      (yes-or-no-p (format "%sPublish %d inline comment(s), %d thread reply/replies, %d overall assessment(s)%s? "
                                           (if (alist-get 'warnings result)
                                               (concat (string-join (alist-get 'warnings result) " ") " ") "")
                                           (alist-get 'inline counts) (alist-get 'replies counts) (alist-get 'overall counts)
                                           (if (and (not (magit-auto-review--gitlab-p)) (alist-get 'verdict result))
                                               (concat "; overall PR verdict: "
                                                       (pcase (alist-get 'verdict result)
                                                         ("REQUEST_CHANGES" "Request changes") ("APPROVE" "Approve") (_ "Comment"))) ""))))
             (magit-auto-review--start
              (magit-auto-review--request "publish" `(confirmation . ,(alist-get 'confirmation result)))
              (lambda (published)
                (magit-auto-review--accept (alist-get 'review published))
                (let* ((review (alist-get 'review published))
                       (urls (delq nil (mapcar (lambda (c) (alist-get 'html_url (alist-get 'receipt c)))
                                               (alist-get 'comments review)))))
                  (when-let ((url (alist-get 'html_url (alist-get 'receipt (alist-get 'last_verdict review)))))
                    (push url urls))
                  (magit-auto-review--notify
                   (if (magit-auto-review--true-p (alist-get 'complete published))
                       (format "Publication confirmed by %s. Expand Published; b opens the comment, L lists receipt URLs." (magit-auto-review--forge-label))
                     (concat "Publication paused: " (alist-get 'reason published))) urls)))))))))))

(defun magit-auto-review-resolve-publication ()
  "Resolve ambiguous posts before allowing editing or a confirmed retry."
  (interactive)
  (when (magit-auto-review--can-leave)
    (magit-auto-review--start (magit-auto-review--request "resolve")
                            (lambda (result) (magit-auto-review--accept (alist-get 'review result))))))

(defun magit-auto-review-new-comment ()
  "Choose a new comment's attachment and compose it before saving a draft."
  (interactive)
  (when (magit-auto-review--can-leave)
    (magit-auto-review--editable)
    (let* ((placement (get-text-property (point) 'auto-review-new-location))
           (title (read-string "Comment title: " nil nil "New comment")))
      (magit-auto-review--new-comment-at title placement))))

(defun magit-auto-review--new-comment-at (title placement)
  "Compose TITLE at PLACEMENT, asking for its attachment when absent."
  (if placement (magit-auto-review--compose-comment title placement)
    (let ((choice (read-char-choice
                   (if (magit-auto-review--supports-p "replies")
                       "Attach new comment to [c]ode, [t]hread, [o]verall PR; [q] cancel: "
                     "Attach new comment to [c]ode, [o]verall MR; [q] cancel: ")
                   (if (magit-auto-review--supports-p "replies") '(?c ?t ?o ?q) '(?c ?o ?q)))))
      (pcase choice
        (?o (magit-auto-review--compose-comment title '((kind . "review"))))
        ((or ?c ?t)
         (magit-auto-review--placement-browser
          nil (if (= choice ?c) 'code 'thread)
          (lambda (chosen) (magit-auto-review--compose-comment title chosen))))))))

(defun magit-auto-review--compose-comment (title placement &optional body)
  "Preview TITLE at PLACEMENT and edit BODY; persist only when saved."
  (magit-auto-review--editable)
  (when (equal (alist-get 'kind placement) "reply") (magit-auto-review--require-feature "replies"))
  (when magit-auto-review--editor (user-error "Finish the current inline edit first"))
  (let* ((original magit-auto-review--review)
         (result (magit-auto-review--call
                  (magit-auto-review--request "preview-comment" `(title . ,title)
                                             `(placement . ,placement) `(body . ,(or body "")))))
         (id (alist-get 'comment result)))
    (magit-auto-review--accept (alist-get 'review result) id)
    (magit-auto-review--goto-comment id t)
    (magit-auto-review-edit)
    (setq magit-auto-review--editor (plist-put magit-auto-review--editor :new t)
          magit-auto-review--editor (plist-put magit-auto-review--editor :original-review original))))

(defun magit-auto-review-follow-up ()
  "Compose a distinct follow-up to the published comment at point."
  (interactive)
  (when (magit-auto-review--can-leave)
    (let* ((comment (magit-auto-review--comment (magit-auto-review--id)))
           (_ (unless (equal (alist-get 'status comment) "published")
                (user-error "Follow-up applies to a published comment; c creates a new comment")))
           (place (alist-get 'placement comment)))
      (magit-auto-review--new-comment-at
       (concat "Follow-up: " (alist-get 'title comment))
       (when (equal (alist-get 'kind place) "reply") place)))))

(defun magit-auto-review-placement ()
  "Choose an attachment using code/conversations, or return to automatic placement."
  (interactive)
  (magit-auto-review--require-current-draft)
  (when (magit-auto-review--can-leave)
    (magit-auto-review--editable)
    (let* ((id (magit-auto-review--id)) (comment (magit-auto-review--comment id)))
      (pcase (read-char-choice
              (format (if (magit-auto-review--supports-p "replies")
                          "Current: %s · %s. Choose [c]ode, [t]hread, [o]verall, [a]utomatic: "
                        "Current: %s · %s. Choose [c]ode, [o]verall, [a]utomatic: ")
                      (magit-auto-review--placement-label comment)
                      (if (magit-auto-review--true-p (alist-get 'override comment)) "manual" "automatic"))
              (if (magit-auto-review--supports-p "replies") '(?c ?t ?o ?a) '(?c ?o ?a)))
        (?c (magit-auto-review--placement-browser id 'code))
        (?t (magit-auto-review--placement-browser id 'thread))
        (?o (magit-auto-review--mutate "placement" `(comment . ,id) '(placement . ((kind . "review")))))
        (?a (magit-auto-review--mutate "automatic" `(comment . ,id)))))))

(defun magit-auto-review--placement-browser (id kind &optional callback)
  "Pick an attachment of KIND for ID, or pass it to CALLBACK for a new comment."
  (when (eq kind 'thread) (magit-auto-review--require-feature "replies"))
  (let* ((origin (current-buffer))
         (review magit-auto-review--review)
         (context (magit-auto-review--request "read"))
         (diff (and (eq kind 'code) (magit-auto-review--call (magit-auto-review--request "diff")))))
    (pop-to-buffer (generate-new-buffer "*Choose comment placement*"))
    (magit-section-mode)
    (magit-auto-review--copy-identity origin)
    (setq-local magit-auto-review--history-origin origin)
    (setq-local magit-auto-review--placement-comment id)
    (setq-local magit-auto-review--placement-callback callback)
    (setq-local magit-auto-review--placement-context context)
    (let ((inhibit-read-only t))
      (magit-insert-section (placement-root)
        (insert (if callback "Select a code line/range or thread; RET starts writing; q cancels without creating a draft.\n\n"
                  "Select a code line/range or thread; RET changes this draft's attachment; q cancels.\n\n"))
        (if (eq kind 'code)
            (magit-auto-review--insert-placement-diff diff)
          (magit-auto-review--insert-placement-threads review))))
    (use-local-map (copy-keymap magit-section-mode-map))
    (local-set-key (kbd "RET") #'magit-auto-review--choose-placement)
    (local-set-key (kbd "q") #'quit-window)
    (local-set-key (kbd "?") #'magit-auto-review-placement-help)
    (goto-char (point-min))))

(defun magit-auto-review-placement-help ()
  "Explain the attachment picker."
  (interactive)
  (message "Move to a code line or thread heading and press RET; select a region for a code range. q cancels."))

(defun magit-auto-review--insert-placement-diff (diff)
  "Insert DIFF rows with whole-line attachment coordinates."
  (dolist (file (alist-get 'diffs diff))
    (magit-insert-section (placement-file (alist-get 'path file))
      (magit-insert-heading (alist-get 'path file))
      (dolist (hunk (alist-get 'hunks file))
        (magit-insert-section (placement-hunk (alist-get 'header hunk))
          (magit-insert-heading (alist-get 'header hunk))
          (dolist (row (alist-get 'rows hunk))
            (let ((begin (point)) (left (equal (alist-get 'kind row) "-")))
              (insert (format "%5s %5s %s%s\n" (or (alist-get 'old row) "") (or (alist-get 'new row) "")
                              (alist-get 'kind row) (alist-get 'text row)))
              (put-text-property begin (point) 'auto-review-choose
                                 `((kind . "inline") (path . ,(alist-get 'path file))
                                   (side . ,(if left "LEFT" "RIGHT"))
                                   (line . ,(alist-get (if left 'old 'new) row)))))))))))

(defun magit-auto-review--insert-placement-threads (review)
  "Insert every saved conversation in REVIEW, including unmatched threads."
  (dolist (thread (alist-get 'items (alist-get 'discussion review)))
    (when (equal (alist-get 'kind thread) "thread")
      (magit-insert-section (placement-thread (alist-get 'key thread))
        (magit-insert-heading
          (format "%s:%s%s%s" (alist-get 'path thread) (or (alist-get 'line thread) (alist-get 'original_line thread))
                  (if (magit-auto-review--true-p (alist-get 'is_resolved thread)) " · resolved" "")
                  (if (magit-auto-review--true-p (alist-get 'is_outdated thread)) " · outdated" "")))
        (magit-auto-review--insert-code
         (or (alist-get (intern (alist-get 'key thread)) (alist-get 'thread_contexts review)) '((rows . nil))))
        (dolist (entry (alist-get 'comments thread))
          (insert (format "@%s\n%s\n\n" (alist-get 'author entry)
                          (magit-auto-review--conversation-body (alist-get 'body entry)))))))))

(defun magit-auto-review--choose-placement ()
  "Attach to the thread/line/range chosen in the contextual picker."
  (interactive)
  (let ((placement (copy-tree (get-text-property (point) 'auto-review-choose)))
        (section (magit-current-section))
        (origin magit-auto-review--history-origin)
        (id magit-auto-review--placement-comment)
        (callback magit-auto-review--placement-callback)
        (context magit-auto-review--placement-context))
    (if (use-region-p)
        (let ((first (get-text-property (region-beginning) 'auto-review-choose))
              (last (get-text-property (1- (region-end)) 'auto-review-choose)))
          (unless (and first last (equal (alist-get 'path first) (alist-get 'path last))
                       (equal (alist-get 'side first) (alist-get 'side last)))
            (user-error "Choose a range on one side of one file"))
          (setq placement (copy-tree last))
          (setf (alist-get 'start_line placement) (alist-get 'line first)))
      (while (and section (not (eq (oref section type) 'placement-thread)))
        (setq section (oref section parent)))
      (when section (setq placement `((kind . "reply") (key . ,(oref section value))))))
    (unless placement (user-error "Move to a code line or a discussion"))
    (unless (buffer-live-p origin) (user-error "The original review buffer has been closed"))
    (with-current-buffer origin
      (when (or magit-auto-review--editor (not (equal context (magit-auto-review--request "read"))))
        (user-error "The review changed; return to it and choose an attachment again"))
      (unless callback (magit-auto-review--mutate "placement" `(comment . ,id) `(placement . ,placement))))
    (quit-window t)
    (pop-to-buffer origin)
    (when callback (funcall callback placement))))

(defun magit-auto-review-diff ()
  "Show the full reviewed PR diff from immutable Git revisions."
  (interactive)
  (let ((result (magit-auto-review--call (magit-auto-review--request "diff")))
        (origin (current-buffer)))
    (pop-to-buffer (generate-new-buffer (format "*Auto-review %s diff*" (magit-auto-review--change-label))))
    (dolist (file (alist-get 'diffs result)) (insert (alist-get 'patch file)))
    (diff-mode)
    (magit-auto-review--copy-identity origin)
    (magit-auto-review-file-mode 1)
    (goto-char (point-min))))

(defvar-local magit-auto-review--elaboration-request nil)
(defvar-local magit-auto-review--elaboration-turn 0)
(defvar magit-auto-review--question-history nil)

(defun magit-auto-review-elaboration-ask (question)
  "Ask QUESTION about this finding and append the model's answer."
  (interactive (list (read-string "Ask about this finding: " nil 'magit-auto-review--question-history)))
  (when (string-blank-p question) (user-error "Enter a follow-up question"))
  (magit-auto-review--start
   (append magit-auto-review--elaboration-request
           `((turn . ,magit-auto-review--elaboration-turn) (question . ,question)))
   (lambda (result)
     (let ((inhibit-read-only t))
       (goto-char (point-max))
       (let ((start (point)))
         (insert "\n\nYou: " question "\n\n" (alist-get 'body result))
         (setq magit-auto-review--elaboration-turn (alist-get 'turn result))
         (goto-char start))))))

(defun magit-auto-review-elaborate (&optional ask)
  "Explain the selected finding.  With prefix ASK, prompt for a specific question."
  (interactive "P")
  (let* ((editor magit-auto-review--editor)
         (id (if editor (plist-get editor :id) (magit-auto-review--id)))
         (comment (magit-auto-review--comment id))
         (origin (point-marker))
         (body (if editor
                   (buffer-substring-no-properties (plist-get editor :start) (plist-get editor :end))
                 (alist-get 'body comment)))
         question)
    (unless (alist-get 'finding_ids comment)
      (user-error "Select a comment linked to review findings"))
    (when ask
      (setq question (read-string "Ask about this finding: " nil 'magit-auto-review--question-history))
      (when (string-blank-p question) (user-error "Enter a question about the finding")))
    (magit-auto-review--start
     (append (magit-auto-review--request "elaborate" `(comment . ,id) `(body . ,body))
             (when ask `((question . ,question))))
     (lambda (result)
       (let ((buffer (generate-new-buffer "*Finding elaboration*"))
             (session magit-auto-review--session))
         (with-current-buffer buffer
           (insert (format "Finding %s · %s\n" (string-join (alist-get 'finding_ids comment) ", ")
                           (or (alist-get 'title comment) id))
                   (if (alist-get 'conversation result) "a ask a follow-up · K cancel · q return to draft\n\n" "\n")
                   "Draft wording used for this explanation:\n" body "\n\n"
                   (if question (concat "You: " question "\n\n") "") (alist-get 'body result))
           (goto-char (point-min))
           (special-mode)
           (magit-auto-review--copy-identity (marker-buffer origin))
           (setq-local magit-auto-review--session session
                       magit-auto-review--generation (alist-get 'generation result))
           (use-local-map (copy-keymap (current-local-map)))
           (when-let ((conversation (alist-get 'conversation result)))
             (setq-local magit-auto-review--elaboration-request
                         (magit-auto-review--request "elaborate" `(conversation . ,conversation) `(comment . ,id)))
             (local-set-key (kbd "a") #'magit-auto-review-elaboration-ask)
             (local-set-key (kbd "L") #'magit-auto-review-log)
             (local-set-key (kbd "K") #'magit-auto-review-cancel-operation))
           (local-set-key (kbd "q")
                          (lambda () (interactive)
                            (quit-window)
                            (when (marker-buffer origin)
                              (pop-to-buffer (marker-buffer origin))
                              (goto-char origin)))))
         (display-buffer buffer))))))

(defun magit-auto-review-adapt ()
  "Explicitly request wording that considers the full attached conversation."
  (interactive)
  (magit-auto-review--require-feature "replies")
  (magit-auto-review--require-current-draft)
  (when (magit-auto-review--can-leave)
    (let ((id (magit-auto-review--id)) (origin (current-buffer)))
      (magit-auto-review--start
       (magit-auto-review--request "adapt" `(comment . ,id))
       (lambda (result)
         (let ((suggestion (alist-get 'body result)))
           (with-current-buffer (get-buffer-create "*Suggested review wording*")
             (let ((inhibit-read-only t)) (erase-buffer) (insert suggestion) (special-mode)))
           (display-buffer "*Suggested review wording*")
           (when (and (magit-auto-review--can-leave)
                      (yes-or-no-p "Use this proposed wording? Original saved text remains in history. "))
             (with-current-buffer origin
               ;; The request's original revision guards against intervening edits.
               (let* ((request (magit-auto-review--request "mutate" '(operation . "edit") `(comment . ,id) `(body . ,suggestion)))
                      (_ (setf (alist-get 'revision request) (alist-get 'revision result)))
                      (saved (magit-auto-review--call request)))
                 (magit-auto-review--accept (alist-get 'review saved) id))))))))))

(defun magit-auto-review-history ()
  "Browse all saved generations without changing the current review."
  (interactive)
  (let ((history (magit-auto-review--call (magit-auto-review--request "history")))
        (origin (current-buffer)))
    (pop-to-buffer (generate-new-buffer "*Auto-review history*"))
    (magit-section-mode)
    (magit-auto-review--copy-identity origin)
    (setq-local magit-auto-review--history-origin origin)
    (let ((inhibit-read-only t))
      (magit-insert-section (history-root)
        (magit-insert-heading "Saved reviews · RET opens read-only context")
        (dolist (generation (alist-get 'generations history))
          (magit-insert-section (review-generation (alist-get 'generation generation))
            (magit-insert-heading
              (format "%s  %s  %-10s  %s · %d human edits · %d saved versions%s"
                      (substring (or (alist-get 'head generation) "unknown") 0 (min 12 (length (or (alist-get 'head generation) "unknown"))))
                      (or (alist-get 'updated_at generation) (alist-get 'created_at generation))
                      (alist-get 'status generation)
                      (if (equal (alist-get 'analysis_kind generation) "followup") "Limited follow-up" "Full review")
                      (alist-get 'human_edits generation)
                      (alist-get 'saved_versions generation)
                      (if (magit-auto-review--true-p (alist-get 'current generation)) " · current" "")))))))
    (use-local-map (copy-keymap magit-section-mode-map))
    (local-set-key (kbd "RET") #'magit-auto-review-open-generation)
    (local-set-key (kbd "q") #'quit-window)
    (goto-char (point-min))))

(defun magit-auto-review-open-generation ()
  "Open the saved generation under point in a separate contextual buffer."
  (interactive)
  (let* ((section (magit-current-section))
         (generation (and section (eq (oref section type) 'review-generation) (oref section value)))
         (origin magit-auto-review--history-origin)
         (session (buffer-local-value 'magit-auto-review--session origin))
         (directory (buffer-local-value 'default-directory origin)))
    (unless generation (user-error "Move to a saved generation"))
    (pop-to-buffer (generate-new-buffer "*Auto-review saved generation*"))
    (magit-auto-review-mode)
    (magit-auto-review--copy-identity origin)
    (setq default-directory directory magit-auto-review--session session
          magit-auto-review--generation generation magit-auto-review--history-origin origin
          magit-auto-review--history-view t)
    (magit-auto-review-refresh)))

(defun magit-auto-review-recover ()
  "Recover the selected saved comment/version/document into a current draft."
  (interactive)
  (let* ((section (magit-current-section))
         (version (and section (eq (oref section type) 'review-version) (oref section value)))
         (document (and section (eq (oref section type) 'review-document) (oref section value)))
         (id (unless document (or (car version) (magit-auto-review--id))))
         (source magit-auto-review--generation)
         (origin (or magit-auto-review--history-origin (current-buffer))))
    (unless (buffer-live-p origin) (user-error "Open the current review first"))
    (with-current-buffer origin
      (when (magit-auto-review--can-leave)
        ;; Recovery always reads the current generation, even if the origin
        ;; has not yet learned that a newer generation completed.
        (magit-auto-review-refresh t)
        (let* ((choices (cons '("New Unstaged comment" . nil)
                              (mapcar (lambda (c) (cons (alist-get 'title c) (alist-get 'id c)))
                                      (cl-remove-if (lambda (c) (equal (alist-get 'status c) "published"))
                                                    (alist-get 'comments magit-auto-review--review)))))
               (target (cdr (assoc (completing-read "Recover wording into: " choices nil t) choices)))
               (result (magit-auto-review--mutate "recover" `(source_generation . ,source) `(source_comment . ,id)
                                                  `(version . ,(cdr version)) `(document . ,document) `(comment . ,target))))
          (magit-auto-review--render (car (alist-get 'changed result)))
          (magit-auto-review--goto-comment (car (alist-get 'changed result)) t)
          (pop-to-buffer origin))))))

(defun magit-auto-review-recover-edit ()
  "Save an unsaved/stale inline edit as a new Unstaged draft in the current review."
  (interactive)
  (unless magit-auto-review--editor (user-error "No unsaved inline edit is active"))
  (let* ((body (buffer-substring-no-properties (plist-get magit-auto-review--editor :start) (plist-get magit-auto-review--editor :end)))
         (current (magit-auto-review--call `((command . "read") (session . ,magit-auto-review--session))))
         (request `((command . "mutate") (session . ,magit-auto-review--session)
                    (generation . ,(alist-get 'generation current)) (revision . ,(alist-get 'revision current))
                    (operation . "create") (title . "Recovered unsaved comment") (body . ,body)))
         (result (magit-auto-review--call request)))
    (magit-auto-review--finish-edit)
    (magit-auto-review--accept (alist-get 'review result) (car (alist-get 'changed result)))))

(defun magit-auto-review-browse ()
  "Open the posted comment at point, or this PR, in the browser."
  (interactive)
  (let* ((comment (ignore-errors (magit-auto-review--comment (magit-auto-review--id))))
         (url (or (alist-get 'html_url (alist-get 'receipt comment))
                  (alist-get 'url magit-auto-review--review))))
    (unless url (user-error "No %s URL is available here" (magit-auto-review--forge-label)))
    (browse-url url)))

(defun magit-auto-review--mutable-p ()
  "Whether the displayed review supports draft mutations."
  (and magit-auto-review--review (not magit-auto-review--editor)
       (not magit-auto-review--history-view)
       (not (magit-auto-review--true-p (alist-get 'historical magit-auto-review--review)))))

(defun magit-auto-review--status-p (&rest statuses)
  "Whether the comment at point has one of STATUSES."
  (when-let ((comment (ignore-errors (magit-auto-review--comment (magit-auto-review--id)))))
    (member (alist-get 'status comment) statuses)))

(defun magit-auto-review--draft-p ()
  "Whether point is on a mutable draft."
  (and (magit-auto-review--mutable-p)
       (not (memq (magit-auto-review--section-context) '(version discussion)))
       (magit-auto-review--status-p "unstaged" "staged" "suppressed")))

(defun magit-auto-review--code-context-p ()
  "Whether a reviewed file can be opened from point."
  (when-let ((comment (ignore-errors (magit-auto-review--comment (magit-auto-review--id)))))
    (let ((context (alist-get 'context comment)))
      (and (alist-get 'path context) (alist-get 'line context)
           (not (alist-get 'file_unavailable context))))))

(defun magit-auto-review--evidence-p ()
  "Whether the selected finding has additional code locations."
  (when-let ((comment (ignore-errors (magit-auto-review--comment (magit-auto-review--id)))))
    (alist-get 'locations comment)))

(defun magit-auto-review--recoverable-p ()
  "Whether point selects historical text that can be recovered."
  (or (and (or magit-auto-review--history-view
               (magit-auto-review--true-p (alist-get 'historical magit-auto-review--review)))
           (magit-auto-review--comment-section))
      (when-let ((section (magit-current-section)))
        (memq (oref section type) '(review-version review-document)))))

(defun magit-auto-review--stage-context-p (status)
  "Whether point is in a mutable STATUS group or one of its comments."
  (and (magit-auto-review--mutable-p)
       (not (memq (magit-auto-review--section-context) '(version discussion)))
       (or (magit-auto-review--status-p status)
           (when-let ((section (magit-current-section)))
             (and (eq (oref section type) 'review-group) (equal (oref section value) status))))))

(defun magit-auto-review--reply-draft-p ()
  "Whether adaptation to a discussion applies here."
  (and (magit-auto-review--supports-p "replies") (magit-auto-review--draft-p)
       (alist-get 'thread (alist-get 'context (magit-auto-review--comment (magit-auto-review--id))))))

(defun magit-auto-review--attention-p ()
  "Whether a changed discussion needs acknowledgement here."
  (and (magit-auto-review--draft-p)
       (alist-get 'needs_attention (magit-auto-review--comment (magit-auto-review--id)))))

(defun magit-auto-review--uncertain-publication-p ()
  "Whether publication recovery is relevant."
  (cl-some (lambda (batch) (cl-some (lambda (action) (member (alist-get 'status action) '("submitting" "ambiguous" "failed")))
                                   (alist-get 'actions batch)))
           (alist-get 'batches magit-auto-review--review)))

(transient-define-prefix magit-auto-review-publish-menu ()
  "Publish exactly the comments shown under Staged."
  :refresh-suffixes t
  [:description (lambda () (if (magit-auto-review--gitlab-p) "Publish Staged · GitLab COMMENT" (concat "Publish Staged · Overall PR verdict: " (magit-auto-review--verdict-label))))
   ("v" "Choose overall PR verdict" magit-auto-review-set-verdict :transient t :if (lambda () (magit-auto-review--supports-p "verdicts")))
   ("p" "Publish staged comments" magit-auto-review-publish)
   ("r" (lambda () (concat "Check uncertain submissions on " (magit-auto-review--forge-label))) magit-auto-review-resolve-publication :if magit-auto-review--uncertain-publication-p)
   ("q" "Close menu" transient-quit-one)])

(transient-define-prefix magit-auto-review-edit-menu ()
  "Save or cancel the active inline comment."
  [:description (lambda () (concat "Inline comment · these actions do not publish to " (magit-auto-review--forge-label)))
   ("l" "Elaborate finding (model)" magit-auto-review-elaborate)
   ("K" "Cancel model operation" magit-auto-review-cancel-operation)
   ("s" "Save draft locally" magit-auto-review-save)
   ("k" (lambda () (if (plist-get magit-auto-review--editor :new) "Cancel new comment" "Cancel edits"))
    magit-auto-review-cancel-edit)
   ("e" "Return to the text" magit-auto-review-return-to-edit)
   ("q" "Keep editing" transient-quit-one)])

(defun magit-auto-review--context-help-lines ()
  "Explain what the selected section represents and which text is outgoing."
  (pcase (magit-auto-review--section-context)
    ('version '("This is earlier saved wording, not an outgoing comment."
                "TAB reads it; y recovers a copy. Saved versions are never published."
                "Empty earlier snapshots are omitted from this view."))
    ('discussion (list (format "These are comments already posted on %s, shown as context." (magit-auto-review--forge-label))
                       "Draft actions do not change these messages."
                       (if (magit-auto-review--supports-p "replies")
                           "Move to Your draft reply to edit or exclude the outgoing reply."
                         "GitLab conversations are read-only.")))
    (_ (if (magit-auto-review--status-p "published")
           '("This comment has already been published. f composes a new follow-up.")
         '("Each item contains one outgoing draft; the code, discussion, and versions are context."
           "k excludes only that draft from publication and keeps its context/history in Suppressed."
           "c on code creates a separate Unstaged draft, shown expanded after saving.")))))

(defun magit-auto-review--context-help (_children)
  "Build explanatory help for the section at point."
  (transient-parse-suffixes 'magit-auto-review-dispatch (magit-auto-review--context-help-lines)))

(defvar-local magit-auto-review--suggestion-origin nil)
(defvar-local magit-auto-review--suggestion-request nil)

(defun magit-auto-review-suggestion-save ()
  "Save replacement text using the original draft revision, retaining failed edits."
  (interactive)
  (unless (buffer-live-p magit-auto-review--suggestion-origin)
    (user-error "The review buffer was closed; keep this replacement for recovery"))
  (let* ((editor (current-buffer))
         (origin magit-auto-review--suggestion-origin)
         (request (append magit-auto-review--suggestion-request
                          `((replacement . ,(buffer-substring-no-properties (point-min) (point-max))))))
         (result (magit-auto-review--call request)))
    (with-current-buffer origin
      (magit-auto-review--accept (alist-get 'review result)))
    (set-buffer-modified-p nil)
    (quit-window nil)
    (kill-buffer editor)
    (pop-to-buffer origin)
    (message "Replacement saved and unstaged. S v verifies before staging.")))

(define-derived-mode magit-auto-review-suggestion-edit-mode text-mode "Suggestion"
  "Edit an exact generated replacement.  Empty text deletes the selected range."
  (setq-local header-line-format "Replacement only; retain final newline. C-c C-c saves; C-c C-k keeps buffer and returns."))
(define-key magit-auto-review-suggestion-edit-mode-map (kbd "C-c C-c") #'magit-auto-review-suggestion-save)
(define-key magit-auto-review-suggestion-edit-mode-map (kbd "C-c C-k") #'quit-window)

(defun magit-auto-review-suggestion-edit ()
  "Edit the selected generated replacement in a separate recovery buffer."
  (interactive)
  (magit-auto-review--require-feature "suggested-changes")
  (magit-auto-review--require-current-draft)
  (when (magit-auto-review--can-leave)
    (magit-auto-review--editable)
    (let* ((id (magit-auto-review--id))
           (suggestion (alist-get 'suggestion (magit-auto-review--comment id)))
           (origin (current-buffer))
           (request (magit-auto-review--request "mutate" '(operation . "suggestion-edit") `(comment . ,id))))
      (unless suggestion (user-error "Select a generated suggestion"))
      (pop-to-buffer (generate-new-buffer "*Review suggestion replacement*"))
      (magit-auto-review-suggestion-edit-mode)
      (setq magit-auto-review--suggestion-origin origin magit-auto-review--suggestion-request request)
      (insert (alist-get 'replacement suggestion))
      (set-buffer-modified-p nil))))

(defun magit-auto-review-suggestion-remove ()
  "Remove the selected suggestion while keeping its ordinary finding."
  (interactive)
  (magit-auto-review--require-feature "suggested-changes")
  (magit-auto-review--require-current-draft)
  (when (magit-auto-review--can-leave)
    (magit-auto-review--mutate "suggestion-remove" `(comment . ,(magit-auto-review--id)))))

(defun magit-auto-review-suggestion-verify ()
  "Verify active suggestions independently and together through the backend."
  (interactive)
  (magit-auto-review--require-feature "suggested-changes")
  (when (magit-auto-review--can-leave)
    (magit-auto-review--editable)
    (magit-auto-review--start
     (magit-auto-review--request "verify-suggestions")
     (lambda (result)
       (unless magit-auto-review--editor
         (magit-auto-review--accept (alist-get 'review result)))
       (magit-auto-review--notify "Suggestion verification finished. Inspect evidence and blockers before staging.")))))

(transient-define-prefix magit-auto-review-suggestion-menu ()
  "Inspect the displayed suggestion diff and manage its exact replacement."
  ["Suggested changes"
   ("e" "Edit generated replacement" magit-auto-review-suggestion-edit)
   ("v" "Verify active suggestions (model)" magit-auto-review-suggestion-verify)
   ("k" "Remove suggestion, retain finding" magit-auto-review-suggestion-remove)]
  (interactive)
  (magit-auto-review--require-feature "suggested-changes")
  (transient-setup 'magit-auto-review-suggestion-menu))

(defvar-local magit-auto-review-environment--save-request nil)

(defun magit-auto-review-environment-available-p ()
  "Return whether the backend advertises environment profiles."
  (member "environment-profiles" (alist-get 'features magit-auto-review--capabilities)))

(defun magit-auto-review-environment--request (action)
  (let ((command (concat "environment-" action)))
    (if (derived-mode-p 'magit-auto-review-owner-mode)
        (let ((batch (magit-auto-review-owner--batch-at-point)))
          (when (and (equal action "apply") (not batch))
            (user-error "Select a stopped fix batch first"))
          (magit-auto-review-owner--request command `(batch . ,(alist-get 'id batch))))
      (magit-auto-review--request command))))

(defun magit-auto-review-environment-generate ()
  "Generate and save a profile using Codex."
  (interactive)
  (let ((request (magit-auto-review-environment--request "generate"))
        (done (lambda (_result) (message "Environment profile saved. Inspect/Edit opens the recipe."))))
    (if (derived-mode-p 'magit-auto-review-owner-mode)
        (magit-auto-review-owner--start request done)
      (magit-auto-review--start request done))))

(defun magit-auto-review-environment-edit ()
  "Open the repository profile for inspection and editing."
  (interactive)
  (let* ((request (magit-auto-review-environment--request "save"))
         (view (magit-auto-review--call (magit-auto-review-environment--request "show")))
         (profile (alist-get 'profile_text view)))
    (unless (stringp profile) (user-error "Environment setup unconfigured. Choose Generate first"))
    (pop-to-buffer (generate-new-buffer "*Review environment*"))
    (setq-local magit-auto-review-environment--save-request request)
    (insert profile)
    (goto-char (point-min))
    (use-local-map (make-sparse-keymap))
    (local-set-key (kbd "C-c C-c") #'magit-auto-review-environment-save)
    (message "Edit the profile, then C-c C-c to validate and save")))

(defun magit-auto-review-environment-save ()
  "Validate and save this environment profile."
  (interactive)
  (magit-auto-review--call
   (append magit-auto-review-environment--save-request
           `((profile_text . ,(buffer-substring-no-properties (point-min) (point-max))))))
  (set-buffer-modified-p nil)
  (message "Environment profile saved"))

(defun magit-auto-review-environment-apply ()
  "Preview and apply the saved profile to this review."
  (interactive)
  (let* ((request (magit-auto-review-environment--request "apply"))
         (preview (magit-auto-review--call (append request '((preview . t))))))
    (if (not (magit-auto-review--true-p (alist-get 'changed preview)))
        (message "This run already uses the saved profile")
      (when (yes-or-no-p (format "Apply profile and reverify %s on resume? "
                                 (mapconcat #'identity (alist-get 'stages preview) ", ")))
        (magit-auto-review--call (append request `((expected_hash . ,(alist-get 'profile_hash preview)))))
        (when (derived-mode-p 'magit-auto-review-owner-mode)
          (magit-auto-review-owner--accept
           (magit-auto-review--call (magit-auto-review-owner--request "owner-read"))))
        (message "Profile applied. Resume the selected review.")))))

(transient-define-prefix magit-auto-review-environment-menu ()
  "Manage the repository verification environment."
  [["Verification environment"
    ("g" "Generate with Codex" magit-auto-review-environment-generate)
    ("e" "Inspect/Edit profile" magit-auto-review-environment-edit)
    ("a" "Apply to stopped review" magit-auto-review-environment-apply)]])

(transient-define-prefix magit-auto-review-dispatch ()
  "Inspect, edit, stage, and publish contextual review comments."
  [:class transient-column :setup-children magit-auto-review--context-help]
  [["Comments"
    ("o" "Send to Owner for fixing" magit-auto-review-send-to-owner :if (lambda () (and (magit-auto-review--owner-handoff-p) (magit-auto-review--mutable-p))))
    ("s" "Move to Staged" magit-auto-review-stage :if (lambda () (magit-auto-review--stage-context-p "unstaged")))
    ("u" "Move to Unstaged" magit-auto-review-unstage :if (lambda () (magit-auto-review--stage-context-p "staged")))
    ("e" "Edit displayed comment" magit-auto-review-edit :if magit-auto-review--draft-p)
    ("S" "Suggested change: edit / verify / remove" magit-auto-review-suggestion-menu :if (lambda () (and (magit-auto-review--supports-p "suggested-changes") (magit-auto-review--mutable-p))))
    ("a" (lambda () (if (magit-auto-review--supports-p "replies") "Choose code/thread/overall attachment" "Choose code/overall attachment")) magit-auto-review-placement :inapt-if (lambda () (not (magit-auto-review--draft-p))))
    ("k" "Exclude this draft from publication (Suppressed)" magit-auto-review-suppress :if (lambda () (and (magit-auto-review--draft-p) (magit-auto-review--status-p "unstaged" "staged"))))
    ("r" "Restore to Unstaged" magit-auto-review-restore :if (lambda () (magit-auto-review--stage-context-p "suppressed")))
    ("c" "New comment…" magit-auto-review-new-comment :if magit-auto-review--mutable-p)
    ("f" "New follow-up draft" magit-auto-review-follow-up :if (lambda () (and (magit-auto-review--mutable-p) (magit-auto-review--status-p "published"))))]
   ["Context and history"
    ("w" "Open checkout" magit-auto-review-open-checkout)
    ("Y" "Verification environment" magit-auto-review-environment-menu :if magit-auto-review-environment-available-p)
    ("J" "Execution report" magit-auto-review-execution-report-menu)
    ("E" "Elaborate finding (model)" magit-auto-review-elaborate)
    ("C" "Conversations and follow-up" magit-auto-review-conversations :if (lambda () magit-auto-review--review))
    ("RET" "Reviewed file" magit-auto-review-visit :if magit-auto-review--code-context-p)
    ("d" (lambda () (concat "Full " (magit-auto-review--change-label) " diff")) magit-auto-review-diff :if (lambda () magit-auto-review--review))
    ("l" "Other evidence" magit-auto-review-evidence :if magit-auto-review--evidence-p)
    ("h" "Saved generations" magit-auto-review-history :if (lambda () magit-auto-review--review))
    ("A" "Suggest reply using full discussion (model)" magit-auto-review-adapt :if magit-auto-review--reply-draft-p)
    ("i" "Mark changed discussion as inspected" magit-auto-review-acknowledge :if magit-auto-review--attention-p)
    ("b" (lambda () (format "Open comment / %s on %s" (magit-auto-review--change-label) (magit-auto-review--forge-label))) magit-auto-review-browse)]
   ["Review"
    ("Z" "Branch sync" magit-auto-review-branch-sync :if (lambda () (not (magit-auto-review--gitlab-p))))
    ("M" "Select toolkit" magit-auto-review-select-toolkit :if (lambda () (magit-auto-review--supports-p "toolkits")))
    ("B" "Repository pull requests" magit-auto-review-pull-requests :if (lambda () (magit-auto-review--supports-p "pull-requests")))
    ("g" "Refresh results (history stays pinned)" magit-auto-review-refresh :if (lambda () magit-auto-review--review))
    ("R" "Configure and run/resume…" magit-auto-review-run)
    ("N" "Open current completed review" magit-auto-review-switch-current :if (lambda () (or magit-auto-review--new-ready magit-auto-review--history-view)))
    ("L" "Progress and receipt URLs" magit-auto-review-log)
    ("v" "Choose overall PR verdict" magit-auto-review-set-verdict :if (lambda () (and (magit-auto-review--supports-p "verdicts") (magit-auto-review--mutable-p))))
    ("P" "Publish Staged…" magit-auto-review-publish-menu :if magit-auto-review--mutable-p)
    ("q" "Close menu" transient-quit-one)]
   ["Advanced"
    ("G" (lambda () (concat "Refresh " (magit-auto-review--forge-label) " context")) magit-auto-review-refresh-github :if magit-auto-review--mutable-p)
    ("K" "Cancel model operation" magit-auto-review-cancel-operation :if (lambda () magit-auto-review--operation))
    ("T" "Confirm agent configuration" magit-auto-review-trust-config)
    ("y" "Recover saved wording" magit-auto-review-recover :if magit-auto-review--recoverable-p)]])

(dolist (binding '(("J" . magit-auto-review-execution-report-menu) ("w" . magit-auto-review-open-checkout) ("E" . magit-auto-review-elaborate) ("a" . magit-auto-review-placement) ("r" . magit-auto-review-restore)
                   ("S" . magit-auto-review-suggestion-menu)
                   ("o" . magit-auto-review-send-to-owner)
                   ("B" . magit-auto-review-pull-requests)
                   ("C" . magit-auto-review-conversations)
                   ("R" . magit-auto-review-run) ("N" . magit-auto-review-switch-current)
                   ("G" . magit-auto-review-refresh-github) ("L" . magit-auto-review-log)
                   ("l" . magit-auto-review-evidence) ("y" . magit-auto-review-recover)
                   ("c" . magit-auto-review-new-comment) ("f" . magit-auto-review-follow-up)
                   ("A" . magit-auto-review-adapt) ("i" . magit-auto-review-acknowledge)
                   ("v" . magit-auto-review-set-verdict) ("b" . magit-auto-review-browse)
                   ("K" . magit-auto-review-cancel-operation)
                   ("d" . magit-auto-review-diff) ("C-c C-r" . magit-auto-review-recover-edit)))
  (define-key magit-auto-review-mode-map (kbd (car binding)) (cdr binding)))

(with-eval-after-load 'forge-commands
  (unless (ignore-errors (transient-get-suffix 'forge-dispatch "V"))
    (transient-append-suffix 'forge-dispatch "v p" '("V" "Auto-review" magit-auto-review))))
(with-eval-after-load 'forge-topic
  (unless (ignore-errors (transient-get-suffix 'forge-topic-menu "V"))
    (transient-append-suffix 'forge-topic-menu "/r" '("V" "Auto-review" magit-auto-review))))
(with-eval-after-load 'magit
  (unless (ignore-errors (transient-get-suffix 'magit-dispatch "C-c i"))
    (transient-append-suffix 'magit-dispatch "!" '("C-c i" "Issue inbox" magit-auto-review-issues)))
  (unless (ignore-errors (transient-get-suffix 'magit-dispatch "C-c r"))
    (transient-append-suffix 'magit-dispatch "!" '("C-c r" "Auto-review" magit-auto-review))))

(provide 'magit-auto-review-actions)
;;; magit-auto-review-actions.el ends here
