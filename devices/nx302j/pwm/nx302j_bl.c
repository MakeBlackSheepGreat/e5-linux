// SPDX-License-Identifier: GPL-2.0
/* NX302J c13 lacks CONFIG_PWM. Only gate the inherited PWM0 waveform.
 * UMS9620 offsets and clock order from Spreadtrum pwm-sprd.c. */
#include <linux/clk.h>
#include <linux/io.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/platform_device.h>

#define PRESCALE 0x00
#define MODULUS  0x04
#define DUTY     0x08
#define ENABLE   0x18
#define PRESCALE_MASK GENMASK(7, 0)

struct nx_bl {
	void __iomem *regs;
	struct clk_bulk_data clocks[2];
	struct mutex lock;
	u32 original, period, duty, prescale;
};

static ssize_t pwm0_state_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct nx_bl *bl = dev_get_drvdata(dev);
	ssize_t n;

	mutex_lock(&bl->lock);
	n = sysfs_emit(buf, "prescale=%u mod=%u duty=%u enable=%u original=%u hz=%lu\n",
		(u32)(readl(bl->regs + PRESCALE) & PRESCALE_MASK), readl(bl->regs + MODULUS),
		readl(bl->regs + DUTY), readl(bl->regs + ENABLE), bl->original,
		clk_get_rate(bl->clocks[1].clk));
	mutex_unlock(&bl->lock);
	return n;
}
static DEVICE_ATTR_RO(pwm0_state);

static ssize_t pwm0_gate_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct nx_bl *bl = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u\n", readl(bl->regs + ENABLE));
}

static ssize_t pwm0_gate_store(struct device *dev, struct device_attribute *attr,
			       const char *buf, size_t count)
{
	struct nx_bl *bl = dev_get_drvdata(dev);
	u32 next, prev;
	ssize_t ret = count;

	if (!sysfs_streq(buf, "0") && !sysfs_streq(buf, "1"))
		return -EINVAL;
	next = buf[0] - '0';
	mutex_lock(&bl->lock);
	prev = readl(bl->regs + ENABLE);
	if (bl->original != 1 || prev > 1 || !bl->duty || bl->period > 65535 ||
	    bl->duty > bl->period + 1 || readl(bl->regs + DUTY) != bl->duty ||
	    readl(bl->regs + MODULUS) != bl->period ||
	    (readl(bl->regs + PRESCALE) & PRESCALE_MASK) != bl->prescale) {
		ret = -EIO;
	} else if (prev != next) {
		writel(next, bl->regs + ENABLE);
		if (readl(bl->regs + ENABLE) != next) {
			writel(prev, bl->regs + ENABLE);
			ret = -EIO;
		}
	}
	mutex_unlock(&bl->lock);
	return ret;
}
static DEVICE_ATTR_RW(pwm0_gate);
static struct attribute *nx_attrs[] = {
	&dev_attr_pwm0_state.attr, &dev_attr_pwm0_gate.attr, NULL
};
ATTRIBUTE_GROUPS(nx);

static int nx_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct device_node *node;
	struct of_phandle_args args;
	struct resource *mem;
	struct nx_bl *bl;
	int ret;

	if (!of_machine_is_compatible("sprd,ums9620"))
		return -ENODEV;
	node = of_find_node_by_path("/backlight");
	if (!node)
		return -ENODEV;
	ret = of_parse_phandle_with_args(node, "pwms", "#pwm-cells", 0, &args);
	of_node_put(node);
	if (ret)
		return ret;
	ret = args.np == dev->of_node && args.args_count == 2 &&
		args.args[0] == 0 && args.args[1] == 40000;
	of_node_put(args.np);
	mem = platform_get_resource(pdev, IORESOURCE_MEM, 0);
	if (!ret || !mem || mem->start != 0x64030000 || resource_size(mem) < ENABLE + 4)
		return -ENODEV;
	bl = devm_kzalloc(dev, sizeof(*bl), GFP_KERNEL);
	if (!bl)
		return -ENOMEM;
	bl->regs = devm_platform_ioremap_resource(pdev, 0);
	if (IS_ERR(bl->regs))
		return PTR_ERR(bl->regs);
	bl->clocks[0].id = "enable0";
	bl->clocks[1].id = "pwm0";
	ret = devm_clk_bulk_get(dev, 2, bl->clocks);
	if (ret)
		return ret;
	ret = clk_bulk_prepare_enable(2, bl->clocks);
	if (ret)
		return ret;
	mutex_init(&bl->lock);
	bl->original = readl(bl->regs + ENABLE);
	bl->prescale = readl(bl->regs + PRESCALE) & PRESCALE_MASK;
	bl->period = readl(bl->regs + MODULUS);
	bl->duty = readl(bl->regs + DUTY);
	platform_set_drvdata(pdev, bl);
	return 0;
}

static void nx_remove(struct platform_device *pdev)
{
	struct nx_bl *bl = platform_get_drvdata(pdev);

	if (bl->original == 1 && !readl(bl->regs + ENABLE))
		writel(1, bl->regs + ENABLE);
	clk_bulk_disable_unprepare(2, bl->clocks);
}

static const struct of_device_id nx_match[] = {
	{ .compatible = "sprd,qogirn6pro-pwm" }, {}
};
static struct platform_driver nx_driver = {
	.probe = nx_probe,
	.remove = nx_remove,
	.driver = { .name = "nx302j-bl", .of_match_table = nx_match,
		    .dev_groups = nx_groups },
};
module_platform_driver(nx_driver);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("NX302J TD4160 PWM0 backlight gate for c13");
