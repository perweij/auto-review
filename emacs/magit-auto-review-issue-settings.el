;;; magit-auto-review-issue-settings.el --- Provisional fix-issue choices -*- lexical-binding: t; -*-
;; SPDX-License-Identifier: GPL-3.0-or-later
;;; Commentary:
;; Keep per-issue edits local until explicitly starting a planning operation.
;;; Code:
(require 'magit-auto-review-setup)

(defvar-local magit-auto-review-issue-settings--kept nil
  "Overrides and roles still following defaults after keeping an issue draft.")
(defvar-local magit-auto-review-issue-settings--view nil)
(defvar-local magit-auto-review-issue-settings--draft nil)
(defvar-local magit-auto-review-issue-settings--role nil)

(defconst magit-auto-review-issue-settings--roles
  '((planning . "Planner") (planning_review . "Planning review")
    (planning_synthesis . "Planning synthesis") (fix . "Implementation")
    (first . "Reviewer 1") (second . "Reviewer 2") (processing . "Final synthesis")))

(defun magit-auto-review-issue-settings--choice (role settings)
  (pcase role
    ('first (car (alist-get 'reviewer_slots settings)))
    ('second (cadr (alist-get 'reviewer_slots settings)))
    (_ (alist-get role settings))))

(defun magit-auto-review-issue-settings--label (role settings)
  (if-let* ((choice (magit-auto-review-issue-settings--choice role settings)))
      (format "%s / %s / %s" (alist-get 'provider choice) (alist-get 'model choice)
              (alist-get 'effort choice))
    (if (eq role 'planning_synthesis) "Same as planner" "Off")))

(defun magit-auto-review-issue-settings--active-roles (settings)
  (if (alist-get 'planning_review settings) magit-auto-review-issue-settings--roles
    (assq-delete-all 'planning_synthesis (copy-sequence magit-auto-review-issue-settings--roles))))

(defun magit-auto-review-issue-settings--problem ()
  "Describe missing model choices before starting a new issue.
An unchanged saved workflow may reassess without invoking any models."
  (unless (alist-get 'session_id magit-auto-review-issue-settings--view)
    (let ((draft magit-auto-review-issue-settings--draft))
      (cl-loop for (role . label) in (magit-auto-review-issue-settings--active-roles draft)
               for choice = (magit-auto-review-issue-settings--choice role draft)
               for provider = (alist-get 'provider choice)
               for status = (and provider (alist-get (intern provider) magit-auto-review--setup-status))
               thereis (cond
                        ((not provider) nil)
                        ((not (eq status 'ready)) (format "%s · %s" provider (or status "Loading choices…")))
                        ((not (member (alist-get 'effort choice)
                                      (alist-get 'efforts (magit-auto-review--setup-model-for
                                                           provider (alist-get 'model choice)))))
                         (format "Use s to choose a supported model and effort for %s" label)))))))

(defun magit-auto-review-issue-settings--summary ()
  (let ((settings magit-auto-review-issue-settings--draft))
    (concat
     (mapconcat (lambda (entry)
                  (format "%-20s %s" (cdr entry)
                          (magit-auto-review-issue-settings--label (car entry) settings)))
                (magit-auto-review-issue-settings--active-roles settings) "\n")
     (format "\n%s tests · %s repairs · runtime %s"
             (capitalize (alist-get 'synthesis_tests settings)) (alist-get 'max_repair_cycles settings)
             (or (alist-get 'max_runtime settings) "unlimited"))
     (when-let* ((use (alist-get 'max_weekly_quota_use settings))) (format " · use ≤ %s%%" use))
     (when-let* ((reserve (alist-get 'min_weekly_quota_remaining settings))) (format " · reserve ≥ %s%%" reserve))
     (when-let* ((problem (magit-auto-review-issue-settings--problem))) (concat "\n" problem)))))

(defun magit-auto-review-issue-settings--effective ()
  (let ((settings (copy-tree (alist-get 'settings magit-auto-review-issue-settings--view))))
    (dolist (field (plist-get magit-auto-review-issue-settings--kept :changes))
      (setf (alist-get (car field) settings) (copy-tree (cdr field))))
    settings))

(defun magit-auto-review-issue-settings--diff ()
  "Include discovered defaults and manual edits relative to the backend."
  (let ((baseline (alist-get 'settings magit-auto-review-issue-settings--view)))
    (cl-remove-if (lambda (entry) (equal (cdr entry) (alist-get (car entry) baseline)))
                  magit-auto-review-issue-settings--draft)))

(defun magit-auto-review-issue-settings--options ()
  "Encode changed fields, preserving null choices and JSON slot arrays."
  (when-let* ((changes (copy-tree (magit-auto-review-issue-settings--diff))))
    (when-let* ((slots (alist-get 'reviewer_slots changes)))
      (setf (alist-get 'reviewer_slots changes) (vconcat slots)))
    `((issue_options . ,changes))))

(defun magit-auto-review-issue-settings--target (field)
  (let ((draft magit-auto-review-issue-settings--draft))
    (cond ((eq field 'synthesis_tests) (cons draft field))
          ;; Discovery names the role directly, independent of the current selector.
          ((assq field magit-auto-review-issue-settings--roles)
           (cons (magit-auto-review-issue-settings--choice field draft) 'model))
          (t (cons (magit-auto-review-issue-settings--choice magit-auto-review-issue-settings--role draft)
                   field)))))

(defun magit-auto-review-issue-settings--providers ()
  (delete-dups
   (delq nil (mapcar (lambda (entry)
                       (alist-get 'provider (magit-auto-review-issue-settings--choice
                                             (car entry) magit-auto-review-issue-settings--draft)))
                     (magit-auto-review-issue-settings--active-roles magit-auto-review-issue-settings--draft)))))

(defun magit-auto-review-issue-settings--set (field value)
  (let ((target (car (magit-auto-review-issue-settings--target field))))
    (when (and (eq field 'provider) (not (equal value (alist-get 'provider target))))
      (cl-pushnew magit-auto-review-issue-settings--role magit-auto-review--setup-auto-models)
      (let ((default (alist-get (intern value) (alist-get 'defaults magit-auto-review-issue-settings--view))))
        (setf (alist-get 'model target) (alist-get 'model default)
              (alist-get 'effort target) (alist-get 'effort default))))
    (setf (alist-get field target) value)
    (when (eq field 'model)
      (setq magit-auto-review--setup-auto-models
            (delq magit-auto-review-issue-settings--role magit-auto-review--setup-auto-models))
      (when-let* ((model (magit-auto-review--setup-model-for (alist-get 'provider target) value))
                  (efforts (alist-get 'efforts model)))
        (unless (member (alist-get 'effort target) efforts)
          (setf (alist-get 'effort target) (car efforts)))))
    (when (eq field 'provider) (magit-auto-review-refresh-choices))))

(defun magit-auto-review-issue-settings--edit (role)
  (setq magit-auto-review-issue-settings--role role)
  (let ((draft magit-auto-review-issue-settings--draft))
    (unless (magit-auto-review-issue-settings--choice role draft)
      (pcase role
        ('second
         (let* ((slots (alist-get 'reviewer_slots draft)) (second (copy-tree (car slots))))
           (setf (alist-get 'id second) "reviewer-2"
                 (alist-get 'reviewer_slots draft) (list (car slots) second))))
        ('planning_review
         (setf (alist-get role draft)
               (copy-tree (alist-get 'claude (alist-get 'defaults magit-auto-review-issue-settings--view)))))
        ('planning_synthesis (setf (alist-get role draft) (copy-tree (alist-get 'planning draft)))))
      (magit-auto-review-refresh-choices)))
  (transient-setup 'magit-auto-review-issue-settings--selector))

(defun magit-auto-review-issue-settings--disable ()
  (interactive)
  (let ((role magit-auto-review-issue-settings--role))
    (if (eq role 'second)
        (setf (alist-get 'reviewer_slots magit-auto-review-issue-settings--draft)
              (list (car (alist-get 'reviewer_slots magit-auto-review-issue-settings--draft))))
      (setf (alist-get role magit-auto-review-issue-settings--draft) nil)))
  (transient-setup 'magit-auto-review-issue-settings--menu))

(transient-define-prefix magit-auto-review-issue-settings--selector ()
  "Choose which part of the role to edit."
  [:description (lambda ()
                  (format "%s · %s"
                          (alist-get magit-auto-review-issue-settings--role magit-auto-review-issue-settings--roles)
                          (magit-auto-review-issue-settings--label magit-auto-review-issue-settings--role
                                                                  magit-auto-review-issue-settings--draft)))
   ("p" "Provider" (lambda () (interactive) (magit-auto-review--choice-open 'provider)) :transient t)
   ("m" "Model" (lambda () (interactive) (magit-auto-review--choice-open 'model)) :transient t)
   ("e" "Effort" (lambda () (interactive) (magit-auto-review--choice-open 'effort)) :transient t)
   ("-" (lambda () (if (eq magit-auto-review-issue-settings--role 'planning_synthesis)
                       "Same as planner" "Disable"))
    magit-auto-review-issue-settings--disable
    :if (lambda () (memq magit-auto-review-issue-settings--role '(second planning_review planning_synthesis)))
    :transient t)
   ("q" "Back" (lambda () (interactive) (transient-setup 'magit-auto-review-issue-settings--menu)) :transient t)])

(defun magit-auto-review-issue-settings--rows (_)
  (let ((draft magit-auto-review-issue-settings--draft) (index 0) rows)
    (dolist (entry (magit-auto-review-issue-settings--active-roles draft))
      (let ((role (car entry)))
        (push (list (number-to-string (cl-incf index))
                    (format "%-20s %s%s" (cdr entry) (magit-auto-review-issue-settings--label role draft)
                            (if (magit-auto-review-issue-settings--choice role draft) ""
                              (if (eq role 'planning_synthesis) " · customize" " · enable")))
                    (lambda () (interactive) (magit-auto-review-issue-settings--edit role)) :transient t)
              rows)))
    (dolist (provider (magit-auto-review-issue-settings--providers))
      (push (format "%s metadata · %s" provider (alist-get (intern provider) magit-auto-review--setup-status)) rows))
    (transient-parse-suffixes 'magit-auto-review-issue-settings--menu (nreverse rows))))

(defun magit-auto-review-issue-settings--limit (field)
  (let* ((draft magit-auto-review-issue-settings--draft)
         (current (alist-get field draft))
         (runtime (eq field 'max_runtime))
         (repairs (eq field 'max_repair_cycles))
         (prompt (cond (runtime "Active runtime (30m, 2h, or blank for unlimited): ")
                       (repairs "Maximum repair cycles: ")
                       (t "Weekly quota percentage (over 0 through 100, blank to disable): ")))
         (input (string-trim (read-string prompt (and current (format "%s" current)))))
         (value (cond ((and (not repairs) (string-empty-p input)) nil)
                      (runtime
                       (unless (and (string-match-p (rx string-start (+ digit) (optional "." (+ digit))
                                                        (any "smh") string-end) input)
                                    (> (string-to-number input) 0))
                         (user-error "Use a positive duration such as 30m or 2h"))
                       input)
                      ((and (string-match-p "\\`[0-9]+\\(?:\\.[0-9]+\\)?\\'" input)
                            (> (string-to-number input) 0)
                            (if repairs (integerp (string-to-number input)) (<= (string-to-number input) 100)))
                       (string-to-number input))
                      (t (user-error "Invalid limit")))))
    (setf (alist-get field draft) value)))

(defun magit-auto-review-issue-settings--preset (name)
  (setq magit-auto-review--setup-auto-models (mapcar #'car magit-auto-review-issue-settings--roles))
  (let ((preset (alist-get name (alist-get 'presets magit-auto-review-issue-settings--view))))
    (dolist (key '(planning planning_review planning_synthesis fix reviewer_slots processing))
      (setf (alist-get key magit-auto-review-issue-settings--draft) (copy-tree (alist-get key preset)))))
  (magit-auto-review-refresh-choices))

(defun magit-auto-review-issue-settings--keep ()
  (interactive)
  (setq magit-auto-review-issue-settings--kept
        (list :changes (magit-auto-review-issue-settings--diff) :auto magit-auto-review--setup-auto-models))
  (message "Local choices retained. Use ? to review and start planning."))

(transient-define-prefix magit-auto-review-issue-settings--menu ()
  "Choose issue settings. Only an explicit workflow action saves them."
  :refresh-suffixes t
  [:class transient-column :description "Models · select a row to edit"
   :setup-children magit-auto-review-issue-settings--rows]
  [["Policy and limits"
    ("t" (lambda () (format "Synthesis tests · %s" (alist-get 'synthesis_tests magit-auto-review-issue-settings--draft)))
     (lambda () (interactive) (magit-auto-review--choice-open 'synthesis_tests)) :transient t)
    ("r" (lambda () (format "Repair limit · %s" (alist-get 'max_repair_cycles magit-auto-review-issue-settings--draft)))
     (lambda () (interactive) (magit-auto-review-issue-settings--limit 'max_repair_cycles)) :transient t)
    ("l" (lambda () (format "Active runtime · %s" (or (alist-get 'max_runtime magit-auto-review-issue-settings--draft) "unlimited")))
     (lambda () (interactive) (magit-auto-review-issue-settings--limit 'max_runtime)) :transient t)
    ("u" (lambda () (format "Max weekly use · %s" (or (alist-get 'max_weekly_quota_use magit-auto-review-issue-settings--draft) "off")))
     (lambda () (interactive) (magit-auto-review-issue-settings--limit 'max_weekly_quota_use)) :transient t)
    ("w" (lambda () (format "Min weekly reserve · %s" (or (alist-get 'min_weekly_quota_remaining magit-auto-review-issue-settings--draft) "off")))
     (lambda () (interactive) (magit-auto-review-issue-settings--limit 'min_weekly_quota_remaining)) :transient t)]
   ["Draft"
    ("e" "Preview Economical" (lambda () (interactive) (magit-auto-review-issue-settings--preset 'economical))
     :if (lambda () (alist-get 'presets magit-auto-review-issue-settings--view)) :transient t)
    ("x" "Preview Expensive" (lambda () (interactive) (magit-auto-review-issue-settings--preset 'expensive))
     :if (lambda () (alist-get 'presets magit-auto-review-issue-settings--view)) :transient t)
    ("g" "Refresh choices" magit-auto-review-refresh-choices :transient t)
    ("RET" "Keep for next action" magit-auto-review-issue-settings--keep)
    ("q" "Discard edits" transient-quit-one)]])

(defun magit-auto-review-issue-settings--prepare (resolved)
  "Prepare one draft for the issue summary, selectors and planning request."
  (magit-auto-review--setup-exited)
  (setq magit-auto-review-issue-settings--view resolved
        magit-auto-review-issue-settings--draft (magit-auto-review-issue-settings--effective)
        magit-auto-review--setup-auto-models
        (cond (magit-auto-review-issue-settings--kept
               (copy-sequence (plist-get magit-auto-review-issue-settings--kept :auto)))
              ((not (alist-get 'session_id resolved))
               (mapcar #'car magit-auto-review-issue-settings--roles)))
        magit-auto-review--setup-catalogs nil
        magit-auto-review--setup-owner (current-buffer)
        magit-auto-review--choice-adapter
        '(:menu magit-auto-review-issue-settings--menu
          :extra-menus (magit-auto-review-issues--menu magit-auto-review-issue-settings--selector)
          :all-providers t
          :providers magit-auto-review-issue-settings--providers
          :target magit-auto-review-issue-settings--target
          :set magit-auto-review-issue-settings--set))
  (add-hook 'kill-buffer-hook #'magit-auto-review--setup-stop nil t)
  (magit-auto-review-refresh-choices))

(provide 'magit-auto-review-issue-settings)
;;; magit-auto-review-issue-settings.el ends here
