;;; magit-auto-review-issues.el --- Local issue inbox -*- lexical-binding: t; -*-

;; SPDX-License-Identifier: GPL-3.0-or-later

;;; Commentary:
;; Both views use read-only queries, including while fix-issue owns the lock.

;;; Code:
(require 'magit-auto-review)

(defvar-local magit-auto-review-issues--number nil)
(defvar-local magit-auto-review-issues--timer nil)
(defvar-local magit-auto-review-issues--pending nil)

(defvar magit-auto-review-issues-mode-map
  (let ((map (make-sparse-keymap)))
    (set-keymap-parent map magit-section-mode-map)
    (define-key map (kbd "g") #'magit-auto-review-issues-refresh)
    (define-key map (kbd "RET") #'magit-auto-review-issues-open)
    (define-key map (kbd "q") #'quit-window)
    map))

(define-derived-mode magit-auto-review-issues-mode magit-section-mode "Auto-review Issues"
  "Inspect local issue workflows without starting or resuming work."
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

(defun magit-auto-review-issues--list (rows selected)
  (let (first current)
    (magit-insert-section (issue-inbox)
      (magit-insert-heading (format "Auto-review · Issues · %s" magit-auto-review--repository))
      (insert "Saved workflows in this checkout · RET inspect · g refresh local state · TAB fold · q quit\n\n")
      (unless rows (insert "No saved fix-issue workflows in this checkout.\n"))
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
            (insert "\n")))))
    (or current first)))

(defun magit-auto-review-issues--detail (row)
  (magit-insert-section (issue-detail magit-auto-review-issues--number)
    (magit-insert-heading (format "#%d  %s" magit-auto-review-issues--number
                                 (magit-auto-review-issues--title row)))
    (insert (magit-auto-review-issues--summary row) "\n"
            "g refresh local state · TAB fold · q return\n\n")
    (when-let* ((error (alist-get 'error row))) (insert error "\n\n"))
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
          (insert "\n"))))
    (let ((usage (alist-get 'usage row)))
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
         (selected (and old (eq (oref old type) 'issue-task) (oref old value)))
         (rows (if magit-auto-review-issues--number (list result) (alist-get 'issues result)))
         (inhibit-read-only t) position)
    (setq magit-auto-review-issues--pending nil header-line-format nil)
    (erase-buffer)
    (if magit-auto-review-issues--number
        (magit-auto-review-issues--detail result)
      (setq position (magit-auto-review-issues--list rows selected)))
    (if-let* ((section (and ident (magit-get-section ident))))
        (goto-char (min (+ (oref section start) offset) (1- (oref section end))))
      (goto-char (or position (point-min))))
    (set-buffer-modified-p nil)
    (if (cl-some (lambda (row) (equal (alist-get 'group row) "running")) rows)
        (unless magit-auto-review-issues--timer
          (setq magit-auto-review-issues--timer
                (run-at-time 10 10 #'magit-auto-review-issues--poll (current-buffer))))
      (magit-auto-review-issues--stop))))

(defun magit-auto-review-issues--request (directory repository number)
  `((cwd . ,directory) (repository . ,repository) (forge . "github")
    ,@(if number `((command . "issue-status") (issue . ,number))
        '((command . "issue-discover")))))

(defun magit-auto-review-issues-refresh ()
  "Reload saved workflows, keeping the display intact on failure."
  (interactive)
  (unless magit-auto-review-issues--pending
    ;; Reopening the inbox may have installed a newer synchronous snapshot.
    (let ((ticket (gensym)))
      (setq magit-auto-review-issues--pending ticket)
      (condition-case err
          (magit-auto-review--async
           (magit-auto-review-issues--request
            default-directory magit-auto-review--repository magit-auto-review-issues--number)
           #'ignore
           (lambda (result)
             (when (eq ticket magit-auto-review-issues--pending)
               (magit-auto-review-issues--accept result)))
           (lambda (failure)
             (when (eq ticket magit-auto-review-issues--pending)
               (setq magit-auto-review-issues--pending nil
                     header-line-format (concat " Refresh failed · " (magit-auto-review--error-message failure)))
               (magit-auto-review-issues--stop))))
        (error
         (setq magit-auto-review-issues--pending nil)
         (magit-auto-review-issues--stop)
         (signal (car err) (cdr err)))))))

(defun magit-auto-review-issues--display (directory repository number result)
  (pop-to-buffer (get-buffer-create
                  (format "*Auto-review Issues %s%s (%s)*" repository
                          (if number (format " #%d" number) "")
                          (abbreviate-file-name directory))))
  (unless (derived-mode-p 'magit-auto-review-issues-mode) (magit-auto-review-issues-mode))
  (setq default-directory directory magit-auto-review--repository repository
        magit-auto-review--forge "github" magit-auto-review-issues--number number)
  (magit-auto-review-issues--accept result))

(defun magit-auto-review-issues-open ()
  "Inspect the saved workflow at point."
  (interactive)
  (if magit-auto-review-issues--number
      (magit-section-toggle (magit-current-section))
    (let ((number (magit-section-value-if 'issue-task)))
      (unless number (user-error "Select a saved issue first"))
      (magit-auto-review-issues--display
       default-directory magit-auto-review--repository number
       (magit-auto-review--call (magit-auto-review-issues--request
                                 default-directory magit-auto-review--repository number))))))

;;;###autoload
(defun magit-auto-review-issues ()
  "Open the current repository's local fix-issue inbox."
  (interactive)
  (when (magit-auto-review--gitlab-p) (user-error "Issues requires GitHub"))
  (let* ((directory (or (magit-toplevel) default-directory))
         (capabilities (magit-auto-review--call '((command . "capabilities") (forge . "github")))))
    (unless (member "issue-inbox" (alist-get 'features capabilities))
      (user-error "Update the auto-review backend for issue inbox support"))
    (let* ((result (magit-auto-review--call
                    (magit-auto-review-issues--request directory magit-auto-review--repository nil)))
           (repository (alist-get 'repository result)))
      (unless repository
        (unless (alist-get 'repositories result)
          (user-error "No GitHub remote or saved issue workflows for this checkout"))
        (setq repository (completing-read "Repository: " (alist-get 'repositories result) nil t)
              result (magit-auto-review--call
                      (magit-auto-review-issues--request directory repository nil))))
      (magit-auto-review-issues--display directory repository nil result))))

(provide 'magit-auto-review-issues)
;;; magit-auto-review-issues.el ends here
