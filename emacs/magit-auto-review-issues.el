;;; magit-auto-review-issues.el --- Issue inbox and planning -*- lexical-binding: t; -*-

;; SPDX-License-Identifier: GPL-3.0-or-later

;;; Commentary:
;; Timers only read local data.  GitHub refresh and planning are explicit.

;;; Code:
(require 'magit-auto-review)
(require 'magit-auto-review-issue-settings)

(defvar-local magit-auto-review-issues--view nil)
(defvar-local magit-auto-review-issues--notice nil)
(defvar-local magit-auto-review-issues--inbox nil)
(defvar-local magit-auto-review-issues--running nil)

(defun magit-auto-review-issues--enabled ()
  (member "issue-planning" (alist-get 'features magit-auto-review--capabilities)))

(defvar-local magit-auto-review-issues--number nil)
(defvar-local magit-auto-review-issues--timer nil)
(defvar-local magit-auto-review-issues--pending nil)
(defvar-local magit-auto-review-issues--refresh-needed nil)

(defvar magit-auto-review-issues-mode-map
  (let ((map (make-sparse-keymap)))
    (set-keymap-parent map magit-section-mode-map)
    (define-key map (kbd "g") #'magit-auto-review-issues-refresh)
    (define-key map (kbd "RET") #'magit-auto-review-issues-open)
    (define-key map (kbd "?") #'magit-auto-review-issues-actions)
    (define-key map (kbd "q") #'quit-window)
    map))

(define-derived-mode magit-auto-review-issues-mode magit-section-mode "Auto-review Issues"
  "Inspect issue workflows and explicitly request GitHub refresh or planning."
  (setq-local buffer-read-only t)
  (setq-local revert-buffer-function (lambda (&rest _) (magit-auto-review-issues-refresh)))
  (add-hook 'kill-buffer-hook #'magit-auto-review-issues--stop nil t)
  (add-hook 'change-major-mode-hook #'magit-auto-review-issues--stop nil t))

(defun magit-auto-review-issues--stop ()
  (when magit-auto-review-issues--timer
    (cancel-timer magit-auto-review-issues--timer)
    (setq magit-auto-review-issues--timer nil)))

(defun magit-auto-review-issues--poll (buffer)
  (when (get-buffer-window buffer t)
    (with-current-buffer buffer
      (when (derived-mode-p 'magit-auto-review-issues-mode)
        (magit-auto-review-issues-refresh)))))

(defun magit-auto-review-issues--elapsed (row)
  (if-let* ((seconds (alist-get 'processing_seconds row)))
      (format "%dh %02dm%s" (/ (floor seconds) 3600) (% (/ (floor seconds) 60) 60)
              (if (equal (alist-get 'processing_coverage row) "partial") " (partial)" ""))
    "time unknown"))

(defun magit-auto-review-issues--summary (row)
  (string-join
   (delq nil
         (list (alist-get 'status row)
               (when-let* ((limit (alist-get 'max_repair_cycles row)))
                 (format "repairs %s/%s" (alist-get 'repair_cycles_used row) limit))
               (when-let* ((pr (alist-get 'pr row))) (format "PR #%s" pr))
               (magit-auto-review-issues--elapsed row)))
   " · "))

(defun magit-auto-review-issues--title (row)
  (replace-regexp-in-string "[[:cntrl:]]" " " (alist-get 'title row)))

(defun magit-auto-review-issues--reports (reports)
  (dolist (report reports)
    (let ((file (alist-get 'path report)) (url (alist-get 'url report)))
      (insert (format "  %-22s " "Execution report"))
      (if file
          (insert-text-button
           "Open local report" 'follow-link t 'help-echo file
           'action (lambda (_)
                     (unless (and (file-name-absolute-p file) (not (file-remote-p file))
                                  (file-regular-p file))
                       (user-error "Report is unavailable: %s" file))
                     (find-file file)))
        (insert-text-button url 'follow-link t 'action (lambda (_) (browse-url url))))
      (insert "\n"))))

(defun magit-auto-review-issues--finding (finding)
  (let ((id (alist-get 'id finding)) (original t))
    (magit-insert-section (issue-finding id t)
      (magit-insert-heading
        (format "    %s · %s%s · %s" id
                (if (eq t (alist-get 'disputed finding)) "Disputed · " "")
                (capitalize (alist-get 'status finding))
                (magit-auto-review-issues--title finding)))
      (dolist (event (alist-get 'events finding))
        (let ((kind (alist-get 'kind event)))
          (if (equal kind "observation")
              (progn
                (insert (format "      %s · round %d · tree %.12s · %s · %s\n"
                                (if original "Original finding" "Observation")
                                (alist-get 'round event) (alist-get 'tree event)
                                (alist-get 'severity event) (alist-get 'source event))
                        "      " (magit-auto-review-issues--title event) "\n"
                        (alist-get 'body_md event) "\n")
                (setq original nil))
            (insert (format "      %s · round %d · %s\n" (capitalize kind)
                            (alist-get 'round event) (alist-get 'result event))
                    (alist-get 'reason event) "\n"))
          (insert "      Evidence · " (alist-get 'evidence event) "\n\n"))))))

(defun magit-auto-review-issues--evidence (review)
  (let ((status (alist-get 'status review))
        (batch (alist-get 'batch review))
        (rounds (alist-get 'rounds review))
        (cycles (alist-get 'cycles review))
        (findings (alist-get 'findings review)))
    (magit-insert-section (issue-review batch)
      (magit-insert-heading
        (concat "Acceptance review · " (capitalize status)
                (when-let* ((assessment (alist-get 'assessment review))
                            ((not (equal assessment status))))
                  (concat " · " (replace-regexp-in-string "_" " " assessment)))
                (when rounds (format " · round %d" rounds))))
      (when-let* ((reason (alist-get 'reason review)))
        (insert "  " (propertize reason 'face 'warning) "\n"))
      (when batch
        (insert (format "  Specification v%d · batch %.12s · candidate %.12s\n"
                        (alist-get 'revision review) batch (alist-get 'candidate review))
                "  " (alist-get 'summary review) "\n")
        (dolist (previous '(nil t))
          (when-let* ((gaps (cl-remove-if-not
                             (lambda (gap) (eq previous (< (alist-get 'round gap) rounds)))
                             (alist-get 'verification_gaps review))))
            (magit-insert-section (issue-verification previous previous)
              (magit-insert-heading (format "  %s (%d)" (if previous "Earlier verification gaps" "Verification gaps")
                                            (length gaps)))
              (dolist (gap gaps)
                (insert (format "    Round %d · %s · %s\n" (alist-get 'round gap)
                                (or (alist-get 'category gap) "verification") (alist-get 'command gap))
                        "    " (alist-get 'reason gap) "\n"
                        "    Manual check · " (alist-get 'manual_command gap) "\n")))))
        (magit-insert-section (issue-repairs nil t)
          (magit-insert-heading
            (format "  Repair cycles · %d/%d used" (length cycles) (alist-get 'max_repair_cycles review)))
          (dolist (cycle cycles)
            (insert (format "    Cycle %d · %s · %s\n" (alist-get 'id cycle) (alist-get 'status cycle)
                            (string-join (alist-get 'blockers cycle) ", ")))))
        (when findings
          (magit-insert-section (issue-findings)
            (magit-insert-heading (format "  Findings (%d)" (length findings)))
            (dolist (finding findings) (magit-auto-review-issues--finding finding))))))))

(defun magit-auto-review-issues--list (rows selected)
  (let (first current)
    (magit-insert-section (issue-inbox)
      (magit-insert-heading (format "Auto-review · Issues · %s" magit-auto-review--repository))
      (if (magit-auto-review-issues--enabled)
          (insert "RET inspect · ? actions · ? o by number · g refresh GitHub · TAB fold · q quit\n\n")
        (insert "Saved workflows in this checkout · RET inspect · g refresh local state · TAB fold · q quit\n\n"))
      (unless rows (insert "No saved fix-issue workflows in this checkout.\n\n"))
      (dolist (entry '(("attention" . "Needs your attention") ("running" . "Running")
                       ("ready" . "Ready for review") ("complete" . "Completed")))
        (let* ((key (car entry))
               (items (cl-remove-if-not (lambda (item) (equal (alist-get 'group item) key)) rows)))
          (when items
            (magit-insert-section group (issue-group key (equal key "complete"))
              (magit-insert-heading (format "%s (%d)" (cdr entry) (length items)))
              (dolist (row items)
                (let ((number (alist-get 'issue row))
                      (title (magit-auto-review-issues--title row)))
                  (magit-insert-section (issue-task number)
                    (let ((position (if (oref group hidden) (oref group start) (point))))
                      (unless first (setq first position))
                      (when (equal selected number) (setq current position)))
                    (magit-insert-heading
                      (format "  #%-5d %-42s  %s" number
                              (propertize (truncate-string-to-width title 42 nil nil "…")
                                          'help-echo title)
                              (magit-auto-review-issues--summary row)))))))
            (insert "\n"))))
      (when (magit-auto-review-issues--enabled)
        (let* ((view magit-auto-review-issues--view)
               (open (alist-get 'open_issues view))
               (checked (alist-get 'checked_at view)))
          (magit-insert-section group (issue-group "open")
            (magit-insert-heading
              (if checked (format "Open GitHub issues (%d listed · %d total)"
                                  (length open) (alist-get 'total view))
                "Open GitHub issues"))
            (if checked
                (insert (format "Last fetched %s · saved workflows appear above\n" checked))
              (insert "Press g to fetch the first page, or ? o to open an issue by number.\n"))
            (dolist (row open)
              (let ((number (alist-get 'issue row)))
                (magit-insert-section (issue-task number)
                  (let ((position (if (oref group hidden) (oref group start) (point))))
                    (unless first (setq first position))
                    (when (equal selected number) (setq current position)))
                  (magit-insert-heading
                    (format "  #%-5d %s" number (magit-auto-review-issues--title row))))))
            (when-let* ((after (alist-get 'after view)))
              (magit-insert-section (issue-more after)
                (magit-insert-heading "  Load more…")))))))
    (or current first)))

(defun magit-auto-review-issues--detail (row)
  (magit-insert-section (issue-detail magit-auto-review-issues--number)
    (magit-insert-heading (format "#%d  %s" magit-auto-review-issues--number
                                 (magit-auto-review-issues--title row)))
    (insert (if (equal (alist-get 'group row) "open")
                (format "Open on GitHub · %s · updated %s"
                        (or (alist-get 'author row) "unknown author") (alist-get 'updated_at row))
              (magit-auto-review-issues--summary row))
            "\n" (if (magit-auto-review-issues--enabled) "? actions · " "")
            "g refresh local state · TAB fold · q return\n\n")
    (when magit-auto-review-issues--notice
      (insert (propertize magit-auto-review-issues--notice 'face 'warning) "\n\n"))
    (when-let* ((questions (alist-get 'questions row)))
      (magit-insert-section (issue-questions)
        (magit-insert-heading "Questions · answer on GitHub")
        (dolist (question questions) (insert "  • " question "\n"))))
    (when-let* ((warning (alist-get 'plan_error row))) (insert warning "\n"))
    (when-let* ((plan (alist-get 'plan row)))
      (magit-insert-section (issue-plan (alist-get 'revision plan) t)
        (magit-insert-heading
          (format "Specification v%d · %s" (alist-get 'revision plan)
                  (if (eq t (alist-get 'published plan)) "published" "publication unconfirmed")))
        (insert (alist-get 'body plan) "\n\n")))
    (when-let* ((body (alist-get 'body row)))
      (magit-insert-section (issue-description nil t)
        (magit-insert-heading "Issue description")
        (insert body "\n\n")))
    (when-let* ((error (alist-get 'error row)))
      (unless (equal error magit-auto-review-issues--notice) (insert error "\n\n")))
    (magit-insert-section (issue-workflow)
      (magit-insert-heading "Workflow")
      (dolist (field '((next_action . "Next action") (stage . "Last observed stage")
                       (viewer . "Account") (issue_url . "Issue") (pr_url . "Pull request")
                       (worktree . "Worktree")))
        (when-let* ((value (alist-get (car field) row)))
          (insert (format "  %-22s " (cdr field)))
          (pcase (car field)
            ((or 'issue_url 'pr_url)
             (insert-text-button value 'follow-link t 'action (lambda (_) (browse-url value))))
            ('worktree
             (insert-text-button
              value 'follow-link t 'help-echo "Open worktree in Dired"
              'action (lambda (_)
                        (unless (and (file-name-absolute-p value) (not (file-remote-p value))
                                     (file-directory-p value))
                          (user-error "Worktree is unavailable: %s" value))
                        (dired value))))
            ('next_action (insert (replace-regexp-in-string "_" " " value)))
            (_ (insert value)))
          (insert "\n")))
      (magit-auto-review-issues--reports (alist-get 'reports row)))
    (when-let* ((review (alist-get 'review_evidence row)))
      (magit-auto-review-issues--evidence review))
    (when-let* ((usage (alist-get 'usage row)))
      (magit-insert-section (issue-usage)
        (magit-insert-heading (format "Model usage · %s coverage" (alist-get 'coverage usage)))
        (if (alist-get 'roles usage)
            (progn
              (insert "  Totals by role and model settings, in order of first recorded call.\n")
              (dolist (role (alist-get 'roles usage))
                (let ((calls (alist-get 'calls role))
                      (tokens (alist-get 'total_tokens (alist-get 'usage role))))
                  (insert (format "  %s · %s/%s (%s) · %d %s · %s\n"
                                  (alist-get 'role role) (alist-get 'provider role)
                                  (alist-get 'model role) (alist-get 'effort role)
                                  calls (if (= calls 1) "call" "calls")
                                  (if tokens (format "%s reported tokens" tokens)
                                    "tokens unknown"))))))
          (insert "  " (or (alist-get 'reason usage) "No recorded model calls") "\n"))))))

(defun magit-auto-review-issues--accept (result)
  (let* ((old (and magit-root-section (magit-current-section)))
         (ident (and old (magit-section-ident old)))
         (offset (and old (- (point) (oref old start))))
         (selected (and old
                        (pcase (oref old type)
                          ('issue-task (oref old value))
                          ('issue-more
                           (alist-get 'issue (nth (length (alist-get 'open_issues magit-auto-review-issues--view))
                                                  (alist-get 'open_issues result)))))))
         (rows (if magit-auto-review-issues--number (list result) (alist-get 'issues result)))
         (inhibit-read-only t) position)
    (unless (and (equal (alist-get 'session_id result) (alist-get 'session_id magit-auto-review-issues--view))
                 (equal (alist-get 'sequence result) (alist-get 'sequence magit-auto-review-issues--view)))
      (setq magit-auto-review-issue-settings--kept nil))
    (setq magit-auto-review-issues--pending nil magit-auto-review-issues--view result)
    (unless magit-auto-review-issues--running (setq header-line-format nil))
    (erase-buffer)
    (if magit-auto-review-issues--number
        (magit-auto-review-issues--detail result)
      (setq position (magit-auto-review-issues--list rows selected)))
    ;; Apply the sections' saved and initial folds to the newly inserted text.
    (magit-section-show magit-root-section)
    (if-let* ((section (and ident (magit-get-section ident))))
        (goto-char (min (+ (oref section start) offset) (1- (oref section end))))
      (goto-char (or position (point-min))))
    (set-buffer-modified-p nil)
    (if (cl-some (lambda (row) (equal (alist-get 'group row) "running")) rows)
        (unless magit-auto-review-issues--timer
          (setq magit-auto-review-issues--timer
                (run-at-time 10 10 #'magit-auto-review-issues--poll (current-buffer))))
      (magit-auto-review-issues--stop))
    (when magit-auto-review-issues--refresh-needed
      (setq magit-auto-review-issues--refresh-needed nil)
      (magit-auto-review-issues-refresh))))

(defun magit-auto-review-issues--request (directory repository number)
  `((cwd . ,directory) (repository . ,repository) (forge . "github")
    ,@(when (magit-auto-review-issues--enabled) '((include_open . t)))
    ,@(when (and number (member "issue-evidence" (alist-get 'features magit-auto-review--capabilities)))
        '((include_evidence . t)))
    ,@(if number `((command . "issue-status") (issue . ,number))
        '((command . "issue-discover")))))

(defun magit-auto-review-issues-refresh (&optional remote)
  "Reload local data.  With REMOTE, fetch a GitHub page for the inbox."
  (interactive (list (and (not magit-auto-review-issues--number)
                          (magit-auto-review-issues--enabled) t)))
  (unless magit-auto-review-issues--pending
    ;; Reopening the inbox may have installed a newer synchronous snapshot.
    (let ((ticket (gensym)))
      (setq magit-auto-review-issues--pending ticket)
      (when remote (setq header-line-format " Fetching open issues from GitHub…"))
      (condition-case err
          (magit-auto-review--async
           (append (magit-auto-review-issues--request
                    default-directory magit-auto-review--repository magit-auto-review-issues--number)
                   (cond ((eq remote t) '((refresh . t)))
                         (remote `((after . ,remote)))))
           #'ignore
           (lambda (result)
             (when (eq ticket magit-auto-review-issues--pending)
               (magit-auto-review-issues--accept result)))
           (lambda (failure)
             (when (eq ticket magit-auto-review-issues--pending)
               (setq magit-auto-review-issues--pending nil
                     header-line-format (concat " Refresh failed · " (magit-auto-review--error-message failure)))
               (unless remote (magit-auto-review-issues--stop))
               (when magit-auto-review-issues--refresh-needed
                 (setq magit-auto-review-issues--refresh-needed nil)
                 (magit-auto-review-issues-refresh)))))
        (error
         (setq magit-auto-review-issues--pending nil)
         (magit-auto-review-issues--stop)
         (signal (car err) (cdr err)))))))

(defun magit-auto-review-issues--display (directory repository number result)
  (let ((capabilities magit-auto-review--capabilities)
        (inbox (if magit-auto-review-issues--number magit-auto-review-issues--inbox (current-buffer))))
    (pop-to-buffer (get-buffer-create
                  (format "*Auto-review Issues %s%s (%s)*" repository
                          (if number (format " #%d" number) "")
                          (abbreviate-file-name directory))))
    (unless (derived-mode-p 'magit-auto-review-issues-mode) (magit-auto-review-issues-mode))
    (setq default-directory directory magit-auto-review--repository repository
          magit-auto-review--capabilities capabilities magit-auto-review-issues--inbox (and number inbox)
          magit-auto-review--forge "github" magit-auto-review-issues--number number)
    (magit-auto-review-issues--accept result)))

(defun magit-auto-review-issues-open ()
  "Inspect the selected issue, or load the next page at Load more."
  (interactive)
  (cond
   (magit-auto-review-issues--number (magit-section-toggle (magit-current-section)))
   ((magit-section-value-if 'issue-more) (magit-auto-review-issues-refresh (magit-section-value-if 'issue-more)))
   (t
    (let ((number (magit-section-value-if 'issue-task)))
      (unless number (user-error "Select an issue first"))
      (magit-auto-review-issues--display
       default-directory magit-auto-review--repository number
       (magit-auto-review--call (magit-auto-review-issues--request
                                 default-directory magit-auto-review--repository number)))))))

;;;###autoload
(defun magit-auto-review-issues ()
  "Open saved workflows and cached GitHub issues for this checkout."
  (interactive)
  (when (magit-auto-review--gitlab-p) (user-error "Issues requires GitHub"))
  (let* ((directory (or (magit-toplevel) default-directory))
         (capabilities (magit-auto-review--call '((command . "capabilities") (forge . "github")))))
    (unless (member "issue-inbox" (alist-get 'features capabilities))
      (user-error "Update the auto-review backend for issue inbox support"))
    (let* ((magit-auto-review--capabilities capabilities)
           (result (magit-auto-review--call
                    (magit-auto-review-issues--request directory magit-auto-review--repository nil)))
           (repository (alist-get 'repository result)))
      (unless repository
        (unless (alist-get 'repositories result)
          (user-error "No GitHub remote or saved issue workflows for this checkout"))
        (setq repository (completing-read "Repository: " (alist-get 'repositories result) nil t)
              result (magit-auto-review--call
                      (magit-auto-review-issues--request directory repository nil))))
      (magit-auto-review-issues--display directory repository nil result))))

(defun magit-auto-review-issues--open-number ()
  "Look up a GitHub issue by number when it is absent from the cache."
  (interactive)
  (let* ((number (read-number "Issue number: "))
         (directory default-directory)
         (repository magit-auto-review--repository))
    (unless (and (integerp number) (> number 0)) (user-error "Choose a positive issue number"))
    (magit-auto-review--async
     (cons '(lookup . t) (magit-auto-review-issues--request directory repository number))
     #'ignore
     (lambda (row) (magit-auto-review-issues--display directory repository number row))
     (lambda (err) (message "%s" (magit-auto-review--error-message err))))))

(defun magit-auto-review-issues--plannable ()
  (and (magit-auto-review-issues--enabled)
       magit-auto-review-issues--number (not magit-auto-review-issues--running)
       (or (equal (alist-get 'group magit-auto-review-issues--view) "open")
           (eq (alist-get 'can_plan magit-auto-review-issues--view) t))))

(defun magit-auto-review-issues--update (buffer)
  (when (buffer-live-p buffer)
    (with-current-buffer buffer
      (when (derived-mode-p 'magit-auto-review-issues-mode)
        (if magit-auto-review-issues--pending
            (setq magit-auto-review-issues--refresh-needed t)
          (magit-auto-review-issues-refresh))))))

(defun magit-auto-review-issues--same-version (settings)
  (cl-every (lambda (key) (equal (alist-get key settings) (alist-get key magit-auto-review-issues--view)))
            '(session_id sequence)))

(defun magit-auto-review-issues--outcome (result)
  (let ((checks (alist-get 'checks (alist-get 'eligibility result))))
    (or (alist-get 'message (alist-get 'error result))
        (when (equal (alist-get 'outcome result) "ineligible")
          (mapconcat (lambda (check) (alist-get 'message check))
                     (cl-remove-if (lambda (check) (equal (alist-get 'outcome check) "pass")) checks)
                     " "))
        (alist-get 'outcome result))))

(defun magit-auto-review-issues--plan ()
  "Confirm a planning-only run for the displayed workflow revision."
  (interactive)
  (unless (and (magit-auto-review-issues--plannable)
               magit-auto-review-issue-settings--view
               (magit-auto-review-issues--same-version magit-auto-review-issue-settings--view))
    (user-error "Use ? to check the current issue and its planning settings"))
  (when-let* ((problem (magit-auto-review-issue-settings--problem)))
    (user-error "%s" problem))
  (let* ((view magit-auto-review-issues--view)
         (number magit-auto-review-issues--number)
         (repository magit-auto-review--repository)
         (origin (current-buffer))
         (inbox magit-auto-review-issues--inbox)
         (request (append
                   `((command . "issue-run") (cwd . ,default-directory) (repository . ,repository)
                     (forge . "github") (issue . ,number) (plan_only . t)
                     (expected_session . ,(or (alist-get 'session_id view) "new"))
                     (expected_sequence . ,(alist-get 'sequence view)))
                   (magit-auto-review-issue-settings--options))))
    (when (yes-or-no-p (format "Run planning models and post comments on %s#%d? " repository number))
      (setq magit-auto-review-issues--running t magit-auto-review-issues--notice nil
            header-line-format " Checking eligibility…")
      ;; Keep processing and the inbox callback alive even after the detail buffer closes.
      (let ((worker (generate-new-buffer " *fix-issue planning*")))
        (cl-labels
            ((finish (notice)
               (when (buffer-live-p origin)
                 (with-current-buffer origin
                   (setq magit-auto-review-issues--running nil
                         magit-auto-review-issues--notice notice
                         magit-auto-review-issues--pending nil)
                   (magit-auto-review-issues--update origin)))
               (magit-auto-review-issues--update inbox)
               (when notice (message "Issue #%s · %s" number notice))
               (kill-buffer worker)))
          (with-current-buffer worker
            (condition-case err
                (magit-auto-review--async
                 request
                 (lambda (event)
                   (when (equal (alist-get 'type event) "started")
                     (run-at-time 0.5 nil #'magit-auto-review-issues--update origin)
                     (run-at-time 0.5 nil #'magit-auto-review-issues--update inbox))
                   (when (and (buffer-live-p origin) (alist-get 'message event))
                     (with-current-buffer origin
                       (setq header-line-format
                             (list " Planning · " (truncate-string-to-width
                                                    (car (split-string (alist-get 'message event) "\n")) 100))))))
                 (lambda (result)
                   (finish (when (or (alist-get 'error result) (equal (alist-get 'outcome result) "ineligible"))
                             (magit-auto-review-issues--outcome result))))
                 (lambda (failure) (finish (magit-auto-review--error-message failure))))
              (error (finish (error-message-string err))))))))))

(transient-define-prefix magit-auto-review-issues--menu ()
  "Actions for this issue."
  :refresh-suffixes t
  [:description (lambda ()
                  (if (magit-auto-review-issues--plannable)
                      (magit-auto-review-issue-settings--summary)
                    "Issue actions"))
   ("p" (lambda () (if (alist-get 'session_id magit-auto-review-issues--view)
                       "Reassess after GitHub feedback" "Start planning"))
    magit-auto-review-issues--plan :if magit-auto-review-issues--plannable
    :inapt-if magit-auto-review-issue-settings--problem)
   ("s" "Settings" (lambda () (interactive) (transient-setup 'magit-auto-review-issue-settings--menu))
    :if magit-auto-review-issues--plannable :transient t)
   ("b" "Open discussion on GitHub"
    (lambda () (interactive) (browse-url (alist-get 'issue_url magit-auto-review-issues--view)))
    :if (lambda () magit-auto-review-issues--number))
   ("o" "Open by number" magit-auto-review-issues--open-number)
   ("q" "Close" transient-quit-one)])

(defun magit-auto-review-issues-actions ()
  "Open the actions for the selected issue or look up a number."
  (interactive)
  (unless (magit-auto-review-issues--enabled) (user-error "Update the backend for issue planning"))
  (when (and (not magit-auto-review-issues--number) (magit-section-value-if 'issue-task))
    (magit-auto-review-issues-open))
  (when (magit-auto-review-issues--plannable)
    (let ((resolved (magit-auto-review--call
                     `((command . "issue-settings") (cwd . ,default-directory)
                       (repository . ,magit-auto-review--repository) (issue . ,magit-auto-review-issues--number)))))
      (unless (magit-auto-review-issues--same-version resolved)
        (magit-auto-review-issues-refresh)
        (user-error "The issue changed. Refreshing its saved workflow"))
      (magit-auto-review-issue-settings--prepare resolved)))
  (transient-setup 'magit-auto-review-issues--menu))

(provide 'magit-auto-review-issues)
;;; magit-auto-review-issues.el ends here
