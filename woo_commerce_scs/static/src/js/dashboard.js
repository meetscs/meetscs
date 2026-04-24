/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

class WooDashboard extends Component {
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({
            loading: true,
            error: null,
            totals: {},
            instances: [],
        });

        onWillStart(async () => {
            await this.loadDashboard();
        });
    }

    async loadDashboard() {
        this.state.loading = true;
        this.state.error = null;
        try {
            const data = await this.orm.call(
                "woo.instance.ept",
                "get_multi_instance_dashboard_data",
                []
            );
            this.state.totals = data.totals || {};
            this.state.instances = data.instances || [];
        } catch (error) {
            this.state.error = error?.message || "Failed to load WooCommerce dashboard data.";
        } finally {
            this.state.loading = false;
        }
    }

    openInstance(instanceId) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: "WooCommerce Instance",
            res_model: "woo.instance.ept",
            res_id: instanceId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    openOrders(instanceId) {
        this._openListAction("Orders", "sale.order", [
            ["woo_order_id", "!=", false],
            ["woo_instance_id", "=", instanceId],
        ]);
    }

    openProducts(instanceId) {
        this._openListAction("Products", "woo.product.template.ept", [
            ["woo_instance_id", "=", instanceId],
        ]);
    }

    openCustomers(instanceId) {
        this._openListAction("Customers", "res.partner", [
            ["is_woo_customer", "=", true],
            ["woo_instance_id", "=", instanceId],
        ]);
    }

    openRefunds(instanceId) {
        this._openListAction("Refunds", "account.move", [
            ["move_type", "=", "out_refund"],
            ["woo_instance_id", "=", instanceId],
        ]);
    }

    openCoupons(instanceId) {
        this._openListAction("Coupons", "loyalty.program", [
            ["woo_instance_id", "=", instanceId],
            ["program_type", "=", "coupons"],
        ]);
    }

    openShippedOrders(instanceId) {
        this._openListAction("Shipped Orders", "sale.order", [
            ["woo_order_id", "!=", false],
            ["woo_instance_id", "=", instanceId],
            ["state", "not in", ["draft", "sent", "cancel"]],
            ["updated_in_woo", "=", true],
        ]);
    }

    openUnshippedOrders(instanceId) {
        this._openListAction("Unshipped Orders", "sale.order", [
            ["woo_order_id", "!=", false],
            ["woo_instance_id", "=", instanceId],
            ["state", "!=", "cancel"],
            ["updated_in_woo", "!=", true],
        ]);
    }

    openCancelledOrders(instanceId) {
        this._openListAction("Cancelled Orders", "sale.order", [
            ["woo_order_id", "!=", false],
            ["woo_instance_id", "=", instanceId],
            ["state", "=", "cancel"],
        ]);
    }

    openQueue(instanceId, queueType) {
        this._openListAction(
            queueType === "shipped" ? "Shipped Order Queues" : "Pending Order Queues",
            "woo.order.data.queue.ept",
            [
                ["instance_id", "=", instanceId],
                ["queue_type", "=", queueType],
            ]
        );
    }

    _openListAction(name, model, domain) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name,
            res_model: model,
            view_mode: "list,form",
            views: [[false, "list"], [false, "form"]],
            domain,
            target: "current",
        });
    }

    formatAmount(instance) {
        const amount = instance?.total_sales || 0;
        const symbol = instance?.currency_symbol || "";
        return `${symbol}${amount.toLocaleString()}`;
    }

    formatDate(dateValue) {
        if (!dateValue) {
            return "Not synced yet";
        }
        return dateValue.replace(" ", "  ");
    }

    graphStyle(point, index, points) {
        const safePoints = points?.length ? points : [{ y: 0 }];
        const max = Math.max(...safePoints.map((item) => item.y || 0), 1);
        const value = point?.y || 0;
        const height = Math.max((value / max) * 100, value ? 18 : 10);
        return `height:${height}%; animation-delay:${index * 40}ms;`;
    }

    graphTitle(point, instance) {
        const symbol = instance?.currency_symbol || "";
        const value = point?.y || 0;
        return `Day ${point?.x || ""}: ${symbol}${value.toLocaleString()}`;
    }
}

WooDashboard.template = "woo_commerce_scs.WooDashboard";

registry.category("actions").add("woo_dashboard_client", WooDashboard);
